"""
RecommendationService — фасад модуля рекомендаций Bochflix:
  * изолированная БД `data/recommendations.db` + read-only доступ к `data/cinema.db`;
  * этап A: пассивная read-only синхронизация из `data/users.db`;
  * этап B: приём событий авторизованных пользователей (`ingest_event` / `hooks.py`);
  * этап C: приём строго анонимных хитов гостей (`ingest_guest_hit` -> `rec_guest_hits`);
  * единый гостевой профиль (`profile_type="guest"`) с общим кэшем;
  * целевые методы для `POST /hero-banners` и `POST /for-you` (выдают `ids` и `pnrs`, без утечки `UID`);
  * фоновый пересчёт и graceful degradation.
"""

from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

from . import repository as repo
from .cache import TTLCache
from .config import RecommendationConfig, load_config
from .db import (
    create_sqlite_session_factory,
    resolve_catalog_db_path,
    resolve_recommendations_db_path,
    resolve_users_db_path,
)
from .events import COMPLETION_THRESHOLD, normalize_event_type, normalize_guest_event_type
from .pipeline import (
    LinearRanker,
    PipelineEnv,
    RankedItem,
    UserContext,
    apply_business_rules,
    build_context,
    item_similarities,
    rank_pool,
)
from .profile import process_pending_events
from .snapshot import Item, Snapshot, build_snapshot
from .strategy import (
    Shelf,
    StrategySelector,
    TITLE_FOR_YOU,
    TITLE_NEW_POPULAR,
    TITLE_TRENDING,
    trending_ranked,
)
from .users_sync import sync_from_users_db
from .util import to_iso, utcnow
from .vectors import SparseVector, cosine

log = logging.getLogger("bochflix.recommendations")

TITLE_HERO_BANNER = "Главные баннеры"
TITLE_SIMILAR = "Похожие фильмы и сериалы"


def item_to_dict(item: Item, score: Optional[float] = None, reason: Optional[str] = None) -> Dict[str, Any]:
    return {
        "id": item.id,
        "pnr": item.pnr,
        "title": item.title,
        "poster_url": item.poster_url,
        "mobile_poster": item.mobile_poster,
        "banner": item.banner,
        "movie_page_url": item.movie_page_url,
        "duration": item.duration,
        "quality": item.quality,
        "rating": item.rating,
        "year": item.year,
        "is_hero_banner": item.is_hero_banner,
        "is_series": item.is_series,
        "category_ids": list(item.genres),
        "score": score,
        "reason": reason,
    }


def ranked_to_id_entry(r: RankedItem) -> Dict[str, Any]:
    return {
        "id": r.item.id,
        "pnr": r.item.pnr,
        "score": r.score,
        "reason": r.reason,
    }


def shelf_to_dict(shelf: Shelf) -> Dict[str, Any]:
    return {
        "key": shelf.key,
        "title": shelf.title,
        "items": [item_to_dict(r.item, r.score, r.reason) for r in shelf.items],
    }


def _normalize_id_tuple(values: Optional[Sequence[int]]) -> Optional[Tuple[int, ...]]:
    if values is None:
        return None
    out: List[int] = []
    seen: Set[int] = set()
    for raw in values:
        cid = int(raw)
        if cid > 0 and cid not in seen:
            seen.add(cid)
            out.append(cid)
    return tuple(out)


def _normalize_pnr_tuple(values: Optional[Sequence[str]]) -> Optional[Tuple[str, ...]]:
    if values is None:
        return None
    out: List[str] = []
    seen: Set[str] = set()
    for raw in values:
        p = str(raw or "").strip().upper()
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return tuple(out)


class RecommendationService:
    def __init__(
        self,
        session_factory: Callable[[], Any],
        cfg: Optional[RecommendationConfig] = None,
        clock: Callable[[], datetime] = utcnow,
        *,
        catalog_session_factory: Optional[Callable[[], Any]] = None,
        users_db_path: Optional[Path] = None,
        catalog_db_path: Optional[Path] = None,
    ):
        self.cfg = cfg or load_config()
        self._factory = session_factory
        self._catalog_factory = catalog_session_factory or session_factory
        self._catalog_db_path = Path(catalog_db_path).resolve() if catalog_db_path is not None else None
        self._users_db_path = Path(users_db_path).resolve() if users_db_path is not None else None
        self._clock = clock
        self.cache = TTLCache(maxsize=self.cfg.cache_max_entries)
        self.selector = StrategySelector(self.cfg)
        self._snapshot: Optional[Snapshot] = None
        self._snapshot_lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._schema_ready = False

    # ------------------------------------------------------------------ инфраструктура
    @contextmanager
    def _rec_session(self):
        s = self._factory()
        try:
            yield s
        finally:
            s.close()

    @contextmanager
    def _catalog_session(self):
        s = self._catalog_factory()
        try:
            yield s
        finally:
            s.close()

    # Совместимый псевдоним для тестов и CLI (сессия БД рекомендаций)
    _session = _rec_session

    def ensure_schema(self) -> None:
        if self._schema_ready:
            return
        with self._rec_session() as s:
            repo.create_schema(s)
        self._schema_ready = True

    def get_snapshot(self, force: bool = False) -> Snapshot:
        with self._snapshot_lock:
            snap, now = self._snapshot, self._clock()
            stale = snap is None or (now - snap.built_at).total_seconds() > self.cfg.snapshot_ttl
            if force or stale:
                self.ensure_schema()
                with self._rec_session() as rec_s, self._catalog_session() as cat_s:
                    snap = build_snapshot(rec_s, self.cfg, now, catalog_session=cat_s)
                self._snapshot = snap
            return snap

    def resolve_content_id(
        self,
        *,
        content_id: Optional[int] = None,
        pnr: Optional[str] = None,
    ) -> int:
        """Разрешает `movies.id` по ID или PNR в read-only каталоге; бросает LookupError, если не найден."""
        with self._catalog_session() as cat_s:
            found = repo.resolve_movie_id(cat_s, content_id=content_id, pnr=pnr)
        if found is None:
            ident = content_id if content_id is not None else pnr
            raise LookupError(f"Контент {ident!r} не найден")
        return found

    # ------------------------------------------------------------------ приём событий (этап B и C)
    def ingest_event(
        self,
        user_id: str,
        content_id: int,
        event: str,
        progress_seconds: Optional[float] = None,
        duration_seconds: Optional[float] = None,
        completed: Optional[bool] = None,
        *,
        source_key: Optional[str] = None,
    ) -> str:
        """
        Один дешёвый INSERT в `recommendations.db`.
        Возвращает 'accepted' | 'duplicate'.
        ValueError — неверный тип события или пустой user_id; LookupError — нет фильма в каталоге.
        """
        uid = str(user_id or "").strip()
        if self.cfg.is_guest(uid):
            raise ValueError("События принимаются только от авторизованных пользователей")
        etype = normalize_event_type(event, progress_seconds, duration_seconds, completed)
        self.ensure_schema()
        now = self._clock()
        with self._catalog_session() as cat_s:
            if not repo.movie_exists(cat_s, content_id):
                raise LookupError(f"Контент {content_id} не найден")
        with self._rec_session() as rec_s:
            if source_key is None:
                since = now - timedelta(hours=self.cfg.event_dedup_window_hours)
                if repo.find_recent_duplicate(rec_s, uid, content_id, etype.value, since):
                    return "duplicate"
            inserted = repo.insert_event(
                rec_s,
                uid,
                content_id,
                etype.value,
                now,
                progress_seconds=progress_seconds,
                duration_seconds=duration_seconds,
                source_key=source_key,
            )
            rec_s.commit()
        return "accepted" if inserted else "duplicate"

    def ingest_guest_hit(self, content_id: int, event: str) -> str:
        """
        Этап C: инкремент строго анонимного дневного счётчика интереса гостей (`rec_guest_hits`).
        Не сохраняет user_id, IP, cookie или fingerprint.
        """
        etype = normalize_guest_event_type(event)
        self.ensure_schema()
        with self._catalog_session() as cat_s:
            if not repo.movie_exists(cat_s, content_id):
                raise LookupError(f"Контент {content_id} не найден")
        with self._rec_session() as rec_s:
            repo.increment_guest_hit(rec_s, content_id, etype.value, self._clock(), count=1)
            rec_s.commit()
        return "accepted"

    # ------------------------------------------------------------------ синхронизация users.db (этап A)
    def sync_users_db(self, users_db_path: Optional[Path] = None) -> Dict[str, Any]:
        """Разовый read-only импорт новых записей из `data/users.db` в `rec_events`."""
        self.ensure_schema()
        target = Path(users_db_path).resolve() if users_db_path is not None else self._users_db_path
        with self._rec_session() as rec_s, self._catalog_session() as cat_s:
            summary = sync_from_users_db(rec_s, cat_s, target, self.cfg, now=self._clock())
        return summary.to_dict()

    # ------------------------------------------------------------------ вспомогательные конверты / fallback
    def _ids_envelope(
        self,
        *,
        is_guest: bool,
        strategy: str,
        section_key: str,
        section_title: str,
        ranked: Sequence[RankedItem],
        actions: int = 0,
        degraded: bool = False,
    ) -> Dict[str, Any]:
        """Ответ для целевых POST-ручек (`hero-banners`, `for-you`) БЕЗ раскрытия raw UID."""
        entries = [ranked_to_id_entry(r) for r in ranked]
        return {
            "profile_type": "guest" if is_guest else "user",
            "strategy": strategy,
            "section_key": section_key,
            "section_title": section_title,
            "positive_actions": actions,
            "degraded": degraded,
            "cached": False,
            "generated_at": to_iso(self._clock()),
            "ids": [e["id"] for e in entries],
            "pnrs": [e["pnr"] for e in entries],
            "items": entries,
        }

    def _fallback_ids(
        self,
        *,
        is_guest: bool,
        section_key: str,
        section_title: str,
        limit: int,
        hero_only: bool = False,
        popular_only: bool = False,
        exclude_ids: Optional[Sequence[int]] = None,
        candidate_ids: Optional[Sequence[int]] = None,
        candidate_pnrs: Optional[Sequence[str]] = None,
    ) -> Dict[str, Any]:
        excl = set(exclude_ids or ())
        cand_id_set = set(candidate_ids) if candidate_ids is not None else None
        cand_pnr_set = {p.upper() for p in candidate_pnrs} if candidate_pnrs is not None else None
        entries: List[Dict[str, Any]] = []
        try:
            with self._catalog_session() as cat_s:
                rows = repo.load_top_movies_plain(
                    cat_s,
                    max(limit * 3, 50),
                    hero_only=hero_only,
                    popular_only=popular_only,
                )
                if popular_only and not rows:
                    rows = repo.load_top_movies_plain(cat_s, max(limit * 3, 50))
            for r in rows:
                cid = int(r["id"])
                pnr = str(r.get("pnr") or "")
                if cid in excl:
                    continue
                if cand_id_set is not None and cid not in cand_id_set:
                    continue
                if cand_pnr_set is not None and pnr.upper() not in cand_pnr_set:
                    continue
                entries.append({"id": cid, "pnr": pnr, "score": None, "reason": "top_rated"})
                if len(entries) >= limit:
                    break
        except Exception:
            log.exception("Прямое чтение movies для fallback %s тоже не удалось", section_key)
        return {
            "profile_type": "guest" if is_guest else "user",
            "strategy": "fallback_trending",
            "section_key": section_key,
            "section_title": section_title,
            "positive_actions": 0,
            "degraded": True,
            "cached": False,
            "generated_at": to_iso(self._clock()),
            "ids": [e["id"] for e in entries],
            "pnrs": [e["pnr"] for e in entries],
            "items": entries,
        }

    def _envelope(
        self,
        strategy: str,
        shelves: List[Shelf],
        *,
        is_guest: bool = True,
        actions: int = 0,
        degraded: bool = False,
    ) -> Dict[str, Any]:
        """Ответ legacy-эндпоинтов (`/personal`, `/trending`, `/similar`) БЕЗ раскрытия raw UID."""
        return {
            "profile_type": "guest" if is_guest else "user",
            "strategy": strategy,
            "positive_actions": actions,
            "degraded": degraded,
            "generated_at": to_iso(self._clock()),
            "cached": False,
            "shelves": [shelf_to_dict(sh) for sh in shelves if sh.items],
        }

    def _fallback_trending(self, age_limit: Optional[int], *, is_guest: bool = True) -> Dict[str, Any]:
        """Graceful degradation: при ЛЮБОЙ ошибке расчёта — глобальные тренды; если сломан и снимок — прямой SQL."""
        try:
            return {
                **self._trending_compute(age_limit, self.cfg.shelf_size),
                "profile_type": "guest" if is_guest else "user",
                "strategy": "fallback_trending",
                "degraded": True,
            }
        except Exception:
            log.exception("Fallback через снимок не удался, читаем movies напрямую")
        try:
            with self._catalog_session() as cat_s:
                rows = repo.load_top_movies_plain(cat_s, self.cfg.shelf_size)
            items = [
                {
                    "id": int(r["id"]),
                    "pnr": str(r.get("pnr") or ""),
                    "title": str(r.get("title") or ""),
                    "poster_url": r.get("poster_url"),
                    "mobile_poster": r.get("mobile_poster"),
                    "banner": r.get("banner"),
                    "movie_page_url": r.get("movie_page_url"),
                    "duration": r.get("duration"),
                    "quality": r.get("quality"),
                    "rating": r.get("rating"),
                    "year": r.get("year"),
                    "is_hero_banner": bool(r.get("is_hero_banner")),
                    "is_series": bool(r.get("is_series")),
                    "category_ids": list(repo.parse_ids(r.get("category_ids"))),
                    "score": None,
                    "reason": "top_rated",
                }
                for r in rows
            ]
            shelves = [{"key": "trending", "title": TITLE_TRENDING, "items": items}] if items else []
        except Exception:
            log.exception("Прямое чтение movies тоже не удалось — возвращаем пустую подборку")
            shelves = []
        return {
            "profile_type": "guest" if is_guest else "user",
            "strategy": "fallback_trending",
            "positive_actions": 0,
            "degraded": True,
            "generated_at": to_iso(self._clock()),
            "cached": False,
            "shelves": shelves,
        }

    # ------------------------------------------------------------------ целевые POST-витрины (IDs & PNRs)
    @staticmethod
    def _filter_pool(
        base_items: Sequence[Item],
        candidate_ids: Optional[Tuple[int, ...]],
        candidate_pnrs: Optional[Tuple[str, ...]],
    ) -> List[Item]:
        pool = list(base_items)
        if candidate_ids is not None:
            id_set = set(candidate_ids)
            pool = [it for it in pool if it.id in id_set]
        if candidate_pnrs is not None:
            pnr_set = set(candidate_pnrs)
            pool = [it for it in pool if it.pnr.upper() in pnr_set]
        return pool

    def recommend_hero_banners(
        self,
        user_id: Optional[str],
        *,
        limit: Optional[int] = None,
        age_limit: Optional[int] = None,
        exclude_ids: Optional[Sequence[int]] = None,
        candidate_ids: Optional[Sequence[int]] = None,
        candidate_pnrs: Optional[Sequence[str]] = None,
        watched_penalty: Optional[float] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """
        Целевой метод для `POST /recommendations/hero-banners`.
        Пул строго ограничен фильмами `is_hero_banner = True`.
        Для всех гостей используется единый профиль (`guest_profile_id`) и общий кэш `global_ttl`.
        """
        eff_limit = int(limit or self.cfg.default_banner_limit)
        is_guest = self.cfg.is_guest(user_id)
        uid_norm = None if is_guest else str(user_id).strip()
        cache_owner = self.cfg.guest_profile_id if is_guest else uid_norm
        excl_key = tuple(sorted(_normalize_id_tuple(exclude_ids) or ()))
        cand_ids = _normalize_id_tuple(candidate_ids)
        cand_pnrs = _normalize_pnr_tuple(candidate_pnrs)
        pen = self.cfg.watched_penalty if watched_penalty is None else float(watched_penalty)
        key = ("hero_banner", cache_owner, eff_limit, age_limit, excl_key, cand_ids, cand_pnrs, pen)

        if not force:
            cached = self.cache.get(key)
            if cached is not None:
                return {**cached, "cached": True}

        try:
            result = self._hero_banners_compute(
                uid_norm,
                is_guest=is_guest,
                limit=eff_limit,
                age_limit=age_limit,
                exclude_ids=set(excl_key),
                candidate_ids=cand_ids,
                candidate_pnrs=cand_pnrs,
                watched_penalty=pen,
            )
        except Exception:
            log.exception("Ошибка расчёта Hero Banner (is_guest=%s) — fallback на прямое чтение", is_guest)
            return self._fallback_ids(
                is_guest=is_guest,
                section_key="hero_banner",
                section_title=TITLE_HERO_BANNER,
                limit=eff_limit,
                hero_only=True,
                exclude_ids=excl_key,
                candidate_ids=cand_ids,
                candidate_pnrs=cand_pnrs,
            )

        self.cache.set(key, result, self.cfg.global_ttl if is_guest else self.cfg.personal_ttl)
        return result

    def _hero_banners_compute(
        self,
        uid_norm: Optional[str],
        *,
        is_guest: bool,
        limit: int,
        age_limit: Optional[int],
        exclude_ids: Set[int],
        candidate_ids: Optional[Tuple[int, ...]],
        candidate_pnrs: Optional[Tuple[str, ...]],
        watched_penalty: float,
    ) -> Dict[str, Any]:
        snap = self.get_snapshot()
        base = [it for it in snap.items.values() if it.is_hero_banner]
        pool = self._filter_pool(base, candidate_ids, candidate_pnrs)
        with self._rec_session() as rec_s:
            ctx = build_context(rec_s, snap, self.cfg, uid_norm, age_limit)
            strategy = self.selector.select(uid_norm, ctx.positive_actions)
            env = PipelineEnv(rec_s, snap, self.cfg, self._clock())
            ranked = rank_pool(
                pool,
                strategy.name,
                ctx,
                env,
                limit,
                watched_penalty=watched_penalty,
                exclude=exclude_ids,
            )
        return self._ids_envelope(
            is_guest=is_guest,
            strategy=strategy.name,
            section_key="hero_banner",
            section_title=TITLE_HERO_BANNER,
            ranked=ranked,
            actions=ctx.positive_actions,
        )

    def recommend_for_you(
        self,
        user_id: Optional[str],
        *,
        limit: Optional[int] = None,
        age_limit: Optional[int] = None,
        only_popular_tag: Optional[bool] = None,
        exclude_ids: Optional[Sequence[int]] = None,
        candidate_ids: Optional[Sequence[int]] = None,
        candidate_pnrs: Optional[Sequence[str]] = None,
        watched_penalty: Optional[float] = None,
        force: bool = False,
    ) -> Dict[str, Any]:
        """
        Целевой метод для `POST /recommendations/for-you`.
          * Гость (единый профиль `guest`): `section_key="new_popular"`, `section_title="Новое и популярное"`,
            по умолчанию фильтрует `category_tag IN ('new', 'popular', 'new_popular')` (с fallback на весь каталог).
          * Авторизованный: `section_key="for_you"`, `section_title="Для вас"`,
            по умолчанию ранжирует весь каталог (либо только `new`/`popular`, если `only_popular_tag=True`).
        """
        eff_limit = int(limit or self.cfg.default_for_you_limit)
        is_guest = self.cfg.is_guest(user_id)
        uid_norm = None if is_guest else str(user_id).strip()
        cache_owner = self.cfg.guest_profile_id if is_guest else uid_norm
        use_popular = is_guest if only_popular_tag is None else bool(only_popular_tag)
        section_key = "new_popular" if is_guest else "for_you"
        section_title = TITLE_NEW_POPULAR if is_guest else TITLE_FOR_YOU

        excl_key = tuple(sorted(_normalize_id_tuple(exclude_ids) or ()))
        cand_ids = _normalize_id_tuple(candidate_ids)
        cand_pnrs = _normalize_pnr_tuple(candidate_pnrs)
        pen = self.cfg.watched_penalty if watched_penalty is None else float(watched_penalty)
        key = ("for_you", cache_owner, eff_limit, age_limit, use_popular, excl_key, cand_ids, cand_pnrs, pen)

        if not force:
            cached = self.cache.get(key)
            if cached is not None:
                return {**cached, "cached": True}

        try:
            result = self._for_you_compute(
                uid_norm,
                is_guest=is_guest,
                section_key=section_key,
                section_title=section_title,
                limit=eff_limit,
                age_limit=age_limit,
                use_popular=use_popular,
                exclude_ids=set(excl_key),
                candidate_ids=cand_ids,
                candidate_pnrs=cand_pnrs,
                watched_penalty=pen,
            )
        except Exception:
            log.exception("Ошибка расчёта %s (is_guest=%s) — fallback на прямое чтение", section_key, is_guest)
            return self._fallback_ids(
                is_guest=is_guest,
                section_key=section_key,
                section_title=section_title,
                limit=eff_limit,
                popular_only=use_popular,
                exclude_ids=excl_key,
                candidate_ids=cand_ids,
                candidate_pnrs=cand_pnrs,
            )

        self.cache.set(key, result, self.cfg.global_ttl if is_guest else self.cfg.personal_ttl)
        return result

    def _for_you_compute(
        self,
        uid_norm: Optional[str],
        *,
        is_guest: bool,
        section_key: str,
        section_title: str,
        limit: int,
        age_limit: Optional[int],
        use_popular: bool,
        exclude_ids: Set[int],
        candidate_ids: Optional[Tuple[int, ...]],
        candidate_pnrs: Optional[Tuple[str, ...]],
        watched_penalty: float,
    ) -> Dict[str, Any]:
        snap = self.get_snapshot()
        all_items = list(snap.items.values())
        if use_popular:
            base = [it for it in all_items if it.is_new_or_popular_tag] or all_items
        else:
            base = all_items
        pool = self._filter_pool(base, candidate_ids, candidate_pnrs)
        with self._rec_session() as rec_s:
            ctx = build_context(rec_s, snap, self.cfg, uid_norm, age_limit)
            strategy = self.selector.select(uid_norm, ctx.positive_actions)
            env = PipelineEnv(rec_s, snap, self.cfg, self._clock())
            ranked = rank_pool(
                pool,
                strategy.name,
                ctx,
                env,
                limit,
                watched_penalty=watched_penalty,
                exclude=exclude_ids,
            )
        return self._ids_envelope(
            is_guest=is_guest,
            strategy=strategy.name,
            section_key=section_key,
            section_title=section_title,
            ranked=ranked,
            actions=ctx.positive_actions,
        )

    def rank_candidates(
        self,
        user_id: Optional[str],
        candidate_ids: Sequence[int],
        *,
        mode: str = "default",
        limit: Optional[int] = None,
        age_limit: Optional[int] = None,
        watched_penalty: Optional[float] = None,
        force: bool = False,
    ) -> List[int]:
        """
        Универсальный Python-фасад для переранжирования произвольного списка `movies.id`
        (например, при прямом вызове из `backend/routes/movies.py`).
        Новые фильмы, которых ещё нет в снимке, не теряются и добавляются в конец.
        """
        clean_ids = _normalize_id_tuple(candidate_ids) or ()
        if not clean_ids:
            return []
        eff_limit = len(clean_ids) if limit is None else max(1, int(limit))
        is_guest = self.cfg.is_guest(user_id)
        uid_norm = None if is_guest else str(user_id).strip()
        cache_owner = self.cfg.guest_profile_id if is_guest else uid_norm
        pen = self.cfg.watched_penalty if watched_penalty is None else float(watched_penalty)
        key = ("rank", str(mode), cache_owner, clean_ids, age_limit, pen)

        if not force:
            cached = self.cache.get(key)
            if cached is not None:
                return list(cached[:eff_limit])

        try:
            snap = self.get_snapshot()
            known = [snap.items[cid] for cid in clean_ids if cid in snap.items]
            unknown = [cid for cid in clean_ids if cid not in snap.items]
            with self._rec_session() as rec_s:
                ctx = build_context(rec_s, snap, self.cfg, uid_norm, age_limit)
                strategy = self.selector.select(uid_norm, ctx.positive_actions)
                env = PipelineEnv(rec_s, snap, self.cfg, self._clock())
                ranked = rank_pool(known, strategy.name, ctx, env, len(known), watched_penalty=pen)
            ordered = [r.item.id for r in ranked] + unknown
        except Exception:
            log.exception("Ошибка rank_candidates(mode=%s) — возвращаем исходный порядок", mode)
            return list(clean_ids[:eff_limit])

        self.cache.set(key, tuple(ordered), self.cfg.global_ttl if is_guest else self.cfg.personal_ttl)
        return ordered[:eff_limit]

    # ------------------------------------------------------------------ legacy GET /personal, /trending, /similar, /next
    def personal(self, user_id: Optional[str], age_limit: Optional[int] = None, force: bool = False) -> Dict[str, Any]:
        is_guest = self.cfg.is_guest(user_id)
        uid_norm = None if is_guest else str(user_id).strip()
        cache_owner = self.cfg.guest_profile_id if is_guest else uid_norm
        key = ("personal", cache_owner, age_limit)
        if not force:
            cached = self.cache.get(key)
            if cached is not None:
                return {**cached, "cached": True}
        try:
            result = self._personal_compute(uid_norm, age_limit, is_guest=is_guest)
        except Exception:
            log.exception("Ошибка расчёта персональных рекомендаций — отдаём тренды")
            return self._fallback_trending(age_limit, is_guest=is_guest)
        self.cache.set(key, result, self.cfg.global_ttl if is_guest else self.cfg.personal_ttl)
        return result

    def _personal_compute(
        self,
        uid_norm: Optional[str],
        age_limit: Optional[int],
        *,
        is_guest: bool,
    ) -> Dict[str, Any]:
        snap = self.get_snapshot()
        with self._rec_session() as rec_s:
            ctx = build_context(rec_s, snap, self.cfg, uid_norm, age_limit)
            strategy = self.selector.select(uid_norm, ctx.positive_actions)
            env = PipelineEnv(rec_s, snap, self.cfg, self._clock())
            shelves = strategy.build(ctx, env)
        return self._envelope(strategy.name, shelves, is_guest=is_guest, actions=ctx.positive_actions)

    def trending(self, age_limit: Optional[int] = None, limit: Optional[int] = None) -> Dict[str, Any]:
        eff_limit = int(limit or self.cfg.shelf_size)
        key = ("trending", age_limit, eff_limit)
        cached = self.cache.get(key)
        if cached is not None:
            return {**cached, "cached": True}
        try:
            result = self._trending_compute(age_limit, eff_limit)
        except Exception:
            log.exception("Ошибка расчёта трендов — прямое чтение каталога")
            return self._fallback_trending(age_limit, is_guest=True)
        self.cache.set(key, result, self.cfg.global_ttl)
        return result

    def _trending_compute(self, age_limit: Optional[int], limit: int) -> Dict[str, Any]:
        snap = self.get_snapshot()
        ctx = UserContext(
            None,
            SparseVector(),
            0,
            set(),
            age_limit,
            [],
            {i: it for i, it in snap.items.items() if _age_ok(it, age_limit)},
        )
        env = PipelineEnv(None, snap, self.cfg, self._clock())
        ranked = apply_business_rules(trending_ranked(ctx, env), ctx, limit)
        return self._envelope("trending", [Shelf("trending", TITLE_TRENDING, ranked)], is_guest=True)

    def similar(self, content_id: int, age_limit: Optional[int] = None, limit: Optional[int] = None) -> Dict[str, Any]:
        eff_limit = int(limit or self.cfg.shelf_size)
        key = ("similar", int(content_id), age_limit, eff_limit)
        cached = self.cache.get(key)
        if cached is not None:
            return {**cached, "cached": True}
        snap = self.get_snapshot()
        if content_id not in snap.items:
            snap = self.get_snapshot(force=True)
            if content_id not in snap.items:
                raise LookupError(f"Контент {content_id} не найден")
        try:
            pool = {i: it for i, it in snap.items.items() if _age_ok(it, age_limit)}
            with self._rec_session() as rec_s:
                sims = item_similarities(content_id, PipelineEnv(rec_s, snap, self.cfg, self._clock()), pool)
            ranked = [RankedItem(snap.items[c], round(v, 6), "similar", ["item_to_item"]) for c, v in sims.items()]
            ranked.sort(key=lambda r: (-r.score, -r.item.id))
            result = self._envelope("similar", [Shelf("similar", TITLE_SIMILAR, ranked[:eff_limit])], is_guest=True)
        except Exception:
            log.exception("Ошибка блока «Похожее» для %s — блок скрывается", content_id)
            return self._envelope("similar", [], is_guest=True, degraded=True)
        self.cache.set(key, result, self.cfg.global_ttl)
        return result

    def next_content(
        self,
        after: int,
        user_id: Optional[str] = None,
        progress: Optional[float] = None,
        age_limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        snap = self.get_snapshot()
        cur = snap.items.get(after) or self.get_snapshot(force=True).items.get(after)
        if cur is None:
            raise LookupError(f"Контент {after} не найден")
        snap = self.get_snapshot()
        if progress is not None and progress > 1.0:
            progress /= 100.0

        if cur.series_id is not None:
            nxt = _next_episode(cur, snap, age_limit)
            if nxt is not None:
                return {"kind": "next_episode", "reason": "next_episode_in_series", "item": item_to_dict(nxt)}
        elif progress is not None and progress < COMPLETION_THRESHOLD:
            return {"kind": None, "reason": "progress_below_threshold", "item": None}

        try:
            with self._rec_session() as rec_s:
                ctx = build_context(rec_s, snap, self.cfg, user_id, age_limit)
                ctx.watched.add(after)
                ctx.eligible.pop(after, None)
                env = PipelineEnv(rec_s, snap, self.cfg, self._clock())
                sims = item_similarities(after, env, ctx.eligible)
                ranked_all = LinearRanker().rank(sims.keys(), {}, ctx, env)
                ranked_all.sort(key=lambda r: (-(sims[r.item.id] + 0.25 * r.score), -r.item.id))
                picked = apply_business_rules(ranked_all, ctx, 1)
            if picked:
                return {
                    "kind": "recommended",
                    "reason": "relevant_to_watched",
                    "item": item_to_dict(picked[0].item, picked[0].score, "similar_to_seed"),
                }
        except Exception:
            log.exception("Ошибка выбора следующего контента после %s", after)
        return {"kind": None, "reason": "nothing_to_suggest", "item": None}

    # ------------------------------------------------------------------ фоновый пересчёт
    def refresh(self, force: bool = False, *, sync_users: Optional[bool] = None) -> Dict[str, Any]:
        """
        Тик планировщика (каждые 10 мин) либо ручной запуск:
          1) read-only синхронизация `users.db` -> `rec_events` (этап A);
          2) события -> баллы жанров и профили;
          3) популярность за 30 дней (`rec_events` + анонимные `rec_guest_hits`);
          4) очистка устаревших записей;
          5) пересборка снимка каталога (`movies.year`, `is_hero_banner`, ...);
          6) сброс и прогрев единого гостевого и затронутых персональных кэшей.
        """
        if not self._refresh_lock.acquire(blocking=False):
            return {"skipped": True, "reason": "refresh already running"}
        try:
            self.ensure_schema()
            now = self._clock()
            do_sync = (self.cfg.sync_from_users_db and self._users_db_path is not None) if sync_users is None else bool(sync_users)
            synced_count = 0
            with self._rec_session() as rec_s, self._catalog_session() as cat_s:
                if do_sync and self._users_db_path is not None:
                    try:
                        sync_res = sync_from_users_db(rec_s, cat_s, self._users_db_path, self.cfg, now=now)
                        synced_count = sync_res.total_inserted
                    except Exception:
                        log.exception("Сбой read-only синхронизации users.db — продолжаем с текущими событиями")

                processed = process_pending_events(rec_s, self.cfg, now=now, catalog_session=cat_s)
                stats = repo.compute_popularity(rec_s, now - timedelta(days=self.cfg.popularity_window_days), self.cfg)
                repo.replace_item_stats(rec_s, stats, now)
                purged_events = repo.purge_old_events(rec_s, now - timedelta(days=self.cfg.event_retention_days))
                guest_cutoff = (now - timedelta(days=self.cfg.guest_hits_retention_days)).strftime("%Y-%m-%d")
                purged_guest = repo.purge_old_guest_hits(rec_s, guest_cutoff)
                if purged_events or purged_guest:
                    rec_s.commit()

            snap = self.get_snapshot(force=True)

            if force:
                self.cache.clear()
            else:
                self.cache.invalidate_users(processed.users)
                # При обновлении статистики сбрасываем общий гостевой кэш, чтобы он подхватил новые тренды
                if processed.events > 0:
                    self.cache.invalidate_users([self.cfg.guest_profile_id])

            # Прогрев единого гостевого профиля
            self.recommend_hero_banners(None, force=force)
            self.recommend_for_you(None, force=force)
            if force or self.cache.get(("trending", None, self.cfg.shelf_size)) is None:
                self.trending(None, self.cfg.shelf_size)

            prewarmed = 0
            for uid in sorted(processed.users)[: self.cfg.prewarm_max_users]:
                if not self.cfg.is_synthetic(uid) and not self.cfg.is_guest(uid):
                    self.recommend_hero_banners(uid, force=True)
                    self.recommend_for_you(uid, force=True)
                    self.personal(uid, None, force=True)
                    prewarmed += 1

            return {
                "skipped": False,
                "users_db_synced": synced_count,
                "events_processed": processed.events,
                "users_updated": len(processed.users),
                "items_in_catalog": len(snap.items),
                "users_in_matrix": len(snap.user_vectors),
                "personal_caches_prewarmed": prewarmed,
                "old_events_purged": purged_events,
                "old_guest_hits_purged": purged_guest,
            }
        finally:
            self._refresh_lock.release()

    # ------------------------------------------------------------------ синтетика / матрица (только Admin)
    def seed_synthetic(self, n_users: Optional[int] = None, seed: int = 42, reset: bool = True) -> Dict[str, Any]:
        from .synthetic import seed_synthetic_users

        self.ensure_schema()
        with self._rec_session() as rec_s, self._catalog_session() as cat_s:
            if reset:
                repo.delete_synthetic(rec_s, self.cfg.synthetic_id_prefix)
            summary = seed_synthetic_users(
                rec_s,
                self.cfg,
                n_users=n_users,
                seed=seed,
                now=self._clock(),
                catalog_session=cat_s,
            )
        refreshed = self.refresh(force=True, sync_users=False)
        return {
            "users": summary.users,
            "events": summary.events,
            "user_id_range": [summary.first_user_id, summary.last_user_id],
            "clusters": summary.clusters,
            "refresh": refreshed,
        }

    def clear_synthetic(self) -> Dict[str, Any]:
        self.ensure_schema()
        with self._rec_session() as rec_s:
            repo.delete_synthetic(rec_s, self.cfg.synthetic_id_prefix)
        refreshed = self.refresh(force=True, sync_users=False)
        return {"cleared": True, "refresh": refreshed}

    def export_matrix(self, user_ids: Optional[List[str]] = None) -> Dict[str, Any]:
        self.ensure_schema()
        with self._rec_session() as rec_s, self._catalog_session() as cat_s:
            return repo.export_matrix(
                rec_s,
                user_ids,
                catalog_session=cat_s,
                ignored_slugs=self.cfg.ignored_genre_slugs,
            )

    def user_profile(self, user_id: str, top_neighbors: int = 5) -> Dict[str, Any]:
        """Для админки / защиты работы: баллы по жанрам, число действий и ближайшие соседи по косинусу."""
        uid = str(user_id).strip()
        snap = self.get_snapshot(force=True)
        with self._rec_session() as rec_s:
            vec = repo.load_user_vector(rec_s, uid)
            actions = repo.load_positive_actions(rec_s, uid)
        mine = SparseVector(vec)
        sims = sorted(
            ((cosine(mine, v), other_uid) for other_uid, v in snap.user_vectors.items() if other_uid != uid),
            key=lambda x: (-x[0], x[1]),
        )
        return {
            "user_id": uid,
            "is_synthetic": self.cfg.is_synthetic(uid),
            "positive_actions": actions,
            "strategy": self.selector.select(uid, actions).name,
            "genre_scores": {snap.genres.get(g, str(g)): round(v, 3) for g, v in sorted(vec.items(), key=lambda x: -x[1])},
            "nearest_neighbors": [{"user_id": u, "cosine": round(c, 4)} for c, u in sims[:top_neighbors] if c > 0],
        }


# ---------------------------------------------------------------------- хелперы

def _age_ok(item: Item, age_limit: Optional[int]) -> bool:
    return age_limit is None or item.age_rating is None or item.age_rating <= age_limit


def _next_episode(cur: Item, snap: Snapshot, age_limit: Optional[int]) -> Optional[Item]:
    siblings = [
        i
        for i in snap.items.values()
        if i.series_id == cur.series_id and i.season is not None and i.episode is not None and _age_ok(i, age_limit)
    ]
    ordered = sorted(siblings, key=lambda i: (i.season, i.episode))
    cur_key = (cur.season or 0, cur.episode or 0)
    for it in ordered:
        if (it.season, it.episode) > cur_key:
            return it
    return None


# ---------------------------------------------------------------------- синглтон для роутера / CLI / hooks

_service: Optional[RecommendationService] = None
_owned_engines: List[Any] = []
_service_lock = threading.Lock()


def configure_service(service: Optional[RecommendationService]) -> None:
    global _service
    with _service_lock:
        for eng in _owned_engines:
            try:
                eng.dispose()
            except Exception:
                pass
        _owned_engines.clear()
        _service = service


def get_service() -> RecommendationService:
    """
    Ленивый синглтон на изолированных SQLite-движках:
      * `data/recommendations.db` (read/write, WAL)
      * `data/cinema.db` (строго read-only, `PRAGMA query_only = ON`)
      * `data/users.db` (read-only для синхронизации этапа A)
    """
    global _service
    with _service_lock:
        if _service is None:
            cfg = load_config()
            rec_path = resolve_recommendations_db_path(cfg)
            cat_path = resolve_catalog_db_path(cfg)
            users_path = resolve_users_db_path(cfg)
            rec_engine, rec_factory = create_sqlite_session_factory(
                rec_path, readonly=False, busy_timeout_ms=cfg.sqlite_busy_timeout_ms
            )
            cat_engine, cat_factory = create_sqlite_session_factory(
                cat_path, readonly=True, busy_timeout_ms=cfg.sqlite_busy_timeout_ms
            )
            _owned_engines.extend([rec_engine, cat_engine])
            _service = RecommendationService(
                rec_factory,
                cfg=cfg,
                catalog_session_factory=cat_factory,
                users_db_path=users_path,
                catalog_db_path=cat_path,
            )
        return _service

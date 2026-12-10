"""
Этап A: пассивная read-only синхронизация активности из `data/users.db` в `rec_events`.

Не требует изменений в `user_data/` и `backend/`: открывает `users.db` строго с
`PRAGMA query_only = ON`, читает `Favorites_Link`, `Watch_Later`, `History` и
`Episode_History` и идемпотентно переносит новые события по уникальному `source_key`.
"""

from __future__ import annotations

import logging
import sqlite3
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple, TYPE_CHECKING

from sqlalchemy import text

from . import repository as repo
from .config import RecommendationConfig
from .events import EventType
from .util import from_iso, utcnow

if TYPE_CHECKING:  # pragma: no cover
    from sqlalchemy.orm import Session

log = logging.getLogger("bochflix.recommendations.users_sync")

MIN_ACTIVE_SECONDS_FLOOR = 5


@dataclass
class SyncSummary:
    source_available: bool = False
    favorites_added: int = 0
    watch_later_added: int = 0
    completed_added: int = 0
    active_views_added: int = 0
    early_exits_added: int = 0
    shorts_saved_added: int = 0
    shorts_reactions_added: int = 0
    skipped_missing_movie: int = 0
    skipped_existing: int = 0
    total_inserted: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def is_active_watch(
    position_sec: float,
    duration_sec: Optional[int],
    cfg: RecommendationConfig,
) -> bool:
    """Возвращает True, если просмотр считается активным (по секундам или доле длительности)."""
    if position_sec < MIN_ACTIVE_SECONDS_FLOOR:
        return False
    if position_sec >= cfg.active_view_min_seconds:
        return True
    if duration_sec is not None and duration_sec > 0 and cfg.active_view_min_ratio > 0:
        return (position_sec / float(duration_sec)) >= cfg.active_view_min_ratio
    return False


def is_stale_short_watch(
    position_sec: float,
    duration_sec: Optional[int],
    updated_at: datetime,
    now: datetime,
    cfg: RecommendationConfig,
) -> bool:
    """Эвристика EARLY_EXIT для зависшего короткого просмотра (включается `REC_INFER_EARLY_EXIT=1`)."""
    if position_sec < cfg.early_exit_min_seconds or position_sec > cfg.early_exit_max_seconds:
        return False
    if duration_sec is not None and duration_sec > 0 and cfg.early_exit_max_ratio > 0:
        if (position_sec / float(duration_sec)) >= cfg.early_exit_max_ratio:
            return False
    return (now - updated_at) >= timedelta(hours=cfg.early_exit_stale_hours)


def _open_readonly_sqlite(db_path: Path, busy_timeout_ms: int) -> sqlite3.Connection:
    conn = sqlite3.connect(
        str(db_path.resolve()),
        timeout=max(0.5, float(busy_timeout_ms) / 1000.0),
    )
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)};")
    conn.execute("PRAGMA query_only = ON;")
    conn.execute("PRAGMA temp_store = MEMORY;")
    return conn


def _list_tables(conn: sqlite3.Connection) -> Set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {str(r["name"]) for r in rows}


def _safe_pos_int(raw: Any) -> Optional[int]:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = int(raw)
        return val if val > 0 else None
    except (TypeError, ValueError):
        return None


def sync_from_users_db(
    rec_session: "Session",
    catalog_session: "Session",
    users_db_path: Optional[Path],
    cfg: RecommendationConfig,
    now: Optional[datetime] = None,
) -> SyncSummary:
    """
    Читает `users.db` (read-only) и дозаписывает отсутствующие события в `rec_events`.
    Повторный запуск безопасен: дедупликация гарантируется уникальным `source_key`.
    """
    summary = SyncSummary()
    if users_db_path is None:
        return summary
    db_file = Path(users_db_path)
    if not db_file.is_file():
        return summary

    ref_now = now or utcnow()
    catalog_rows = repo.load_catalog_rows(catalog_session)
    if not catalog_rows:
        summary.source_available = True
        return summary

    movie_durations: Dict[int, Optional[int]] = {}
    for r in catalog_rows:
        mid = int(r["id"])
        movie_durations[mid] = _safe_pos_int(r.get("duration_sec"))
    episode_counts = repo.load_episode_counts(catalog_session)

    # Read-only маппинг shorts_id -> movie_id из таблицы Shorts каталога (если она существует)
    shorts_to_movie: Dict[int, int] = {}
    try:
        has_shorts = catalog_session.execute(
            text("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'Shorts' LIMIT 1")
        ).first()
        if has_shorts is not None:
            for sr in catalog_session.execute(text("SELECT shorts_id, movie_id FROM Shorts")).mappings().all():
                sid = _safe_pos_int(sr.get("shorts_id"))
                mid = _safe_pos_int(sr.get("movie_id"))
                if sid is not None and mid is not None:
                    shorts_to_movie[sid] = mid
    except Exception:
        log.debug("Не удалось прочитать Shorts из каталога при синхронизации users.db", exc_info=True)

    candidates: List[Dict[str, Any]] = []
    seen_keys: Set[str] = set()

    def _queue(
        uid: str,
        mid: int,
        etype: EventType,
        ts_raw: Any,
        source_key: str,
        *,
        progress_sec: Optional[float] = None,
        duration_sec: Optional[float] = None,
    ) -> None:
        if cfg.is_guest(uid) or cfg.is_synthetic(uid):
            return
        if mid not in movie_durations:
            summary.skipped_missing_movie += 1
            return
        if source_key in seen_keys:
            return
        seen_keys.add(source_key)
        candidates.append({
            "user_id": uid,
            "content_id": mid,
            "event_type": etype.value,
            "progress_seconds": progress_sec,
            "duration_seconds": duration_sec,
            "created_at": from_iso(ts_raw) if ts_raw else ref_now,
            "synthetic": False,
            "source_key": source_key,
        })

    conn = _open_readonly_sqlite(db_file, cfg.sqlite_busy_timeout_ms)
    try:
        summary.source_available = True
        tables = _list_tables(conn)

        # 1. Избранное -> FAVORITE_ADDED (+3.0)
        if "Favorites_Link" in tables:
            for row in conn.execute("SELECT UID, movie_id, Added_At FROM Favorites_Link").fetchall():
                uid = str(row["UID"] or "").strip()
                mid = _safe_pos_int(row["movie_id"])
                if not uid or mid is None:
                    continue
                added_at = str(row["Added_At"] or "")
                _queue(uid, mid, EventType.FAVORITE_ADDED, added_at, f"fav:{uid}:{mid}:{added_at}")

        # 2. «Смотреть позже» -> WATCH_LATER_ADDED (+2.0)
        if "Watch_Later" in tables:
            for row in conn.execute("SELECT UID, movie_id, Added_At FROM Watch_Later").fetchall():
                uid = str(row["UID"] or "").strip()
                mid = _safe_pos_int(row["movie_id"])
                if not uid or mid is None:
                    continue
                added_at = str(row["Added_At"] or "")
                _queue(uid, mid, EventType.WATCH_LATER_ADDED, added_at, f"wl:{uid}:{mid}:{added_at}")

        # 3. Прогресс по сериям -> ACTIVE_VIEW на серию; COMPLETED только когда досмотрены все серии
        finished_episodes: Dict[Tuple[str, int], Tuple[Set[Tuple[int, int]], datetime]] = defaultdict(
            lambda: (set(), ref_now)
        )
        if "Episode_History" in tables:
            for row in conn.execute(
                "SELECT UID, movie_id, Season, Episode, Time_code, Updated_At, Finished FROM Episode_History"
            ).fetchall():
                uid = str(row["UID"] or "").strip()
                mid = _safe_pos_int(row["movie_id"])
                season = _safe_pos_int(row["Season"])
                episode = _safe_pos_int(row["Episode"])
                if not uid or mid is None or season is None or episode is None:
                    continue
                time_code = max(0, int(row["Time_code"] or 0))
                finished = bool(row["Finished"])
                ts_raw = row["Updated_At"]
                ts_dt = from_iso(ts_raw) if ts_raw else ref_now
                if finished or time_code >= cfg.active_view_min_seconds:
                    _queue(
                        uid,
                        mid,
                        EventType.ACTIVE_VIEW,
                        ts_dt,
                        f"ep_act:{uid}:{mid}:s{season:02d}e{episode:02d}",
                        progress_sec=float(time_code),
                    )
                if finished:
                    ep_set, prev_dt = finished_episodes[(uid, mid)]
                    ep_set.add((season, episode))
                    finished_episodes[(uid, mid)] = (ep_set, max(prev_dt, ts_dt))

        # Если сериал досмотрен целиком по всем сериям из `episodes` -> COMPLETED
        for (uid, mid), (ep_set, last_dt) in finished_episodes.items():
            total_eps = episode_counts.get(mid, 0)
            if total_eps > 0 and len(ep_set) >= total_eps:
                _queue(uid, mid, EventType.COMPLETED, last_dt, f"hist_done:{uid}:{mid}")

        # 4. Общая история просмотров (фильмы и сводка сериалов)
        if "History" in tables:
            cols = {str(c["name"]) for c in conn.execute("PRAGMA table_info(History)").fetchall()}
            has_ep_cols = "Season" in cols and "Episode" in cols
            ep_select = ", Season, Episode" if has_ep_cols else ", NULL AS Season, NULL AS Episode"
            for row in conn.execute(
                f"SELECT UID, movie_id, Time_code, Updated_At, Finished{ep_select} FROM History"
            ).fetchall():
                uid = str(row["UID"] or "").strip()
                mid = _safe_pos_int(row["movie_id"])
                if not uid or mid is None:
                    continue
                if mid not in movie_durations:
                    summary.skipped_missing_movie += 1
                    continue
                time_code = max(0, int(row["Time_code"] or 0))
                finished = bool(row["Finished"])
                ts_dt = from_iso(row["Updated_At"]) if row["Updated_At"] else ref_now
                dur_sec = movie_durations[mid]
                is_series_row = (
                    episode_counts.get(mid, 0) > 0
                    or (row["Season"] is not None and row["Episode"] is not None)
                )

                if finished and not is_series_row:
                    _queue(
                        uid,
                        mid,
                        EventType.COMPLETED,
                        ts_dt,
                        f"hist_done:{uid}:{mid}",
                        progress_sec=float(time_code),
                        duration_sec=float(dur_sec) if dur_sec else None,
                    )
                elif finished and is_series_row:
                    # Для сериала отдельная завершённая серия уже учитывается как ACTIVE_VIEW;
                    # COMPLETED ставится выше, когда завершены все серии.
                    _queue(
                        uid,
                        mid,
                        EventType.ACTIVE_VIEW,
                        ts_dt,
                        f"hist_act:{uid}:{mid}",
                        progress_sec=float(time_code),
                        duration_sec=float(dur_sec) if dur_sec else None,
                    )
                elif is_active_watch(time_code, dur_sec, cfg):
                    _queue(
                        uid,
                        mid,
                        EventType.ACTIVE_VIEW,
                        ts_dt,
                        f"hist_act:{uid}:{mid}",
                        progress_sec=float(time_code),
                        duration_sec=float(dur_sec) if dur_sec else None,
                    )
                elif cfg.infer_early_exit and is_stale_short_watch(time_code, dur_sec, ts_dt, ref_now, cfg):
                    _queue(
                        uid,
                        mid,
                        EventType.EARLY_EXIT,
                        ts_dt,
                        f"hist_exit:{uid}:{mid}",
                        progress_sec=float(time_code),
                        duration_sec=float(dur_sec) if dur_sec else None,
                    )

        # 5. Сохранённые шорты -> SHORT_SAVED (+2.0)
        if "Shorts_Saved" in tables and shorts_to_movie:
            for row in conn.execute("SELECT uid, shorts_id, added_at FROM Shorts_Saved").fetchall():
                uid = str(row["uid"] or "").strip()
                sid = _safe_pos_int(row["shorts_id"])
                if not uid or sid is None:
                    continue
                mid = shorts_to_movie.get(sid)
                if mid is None:
                    continue
                added_at = str(row["added_at"] or "")
                _queue(uid, mid, EventType.SHORT_SAVED, added_at, f"sh_save:{uid}:{sid}:{added_at}")

        # 6. Реакции на шорты -> SHORT_LIKED (+2.0) / SHORT_DISLIKED (-2.0)
        if "Shorts_Reactions" in tables:
            points_movie_map: Dict[int, int] = {}
            if "Shorts_Points" in tables:
                for prow in conn.execute("SELECT DISTINCT shorts_id, movie_id FROM Shorts_Points").fetchall():
                    sid = _safe_pos_int(prow["shorts_id"])
                    mid = _safe_pos_int(prow["movie_id"])
                    if sid is not None and mid is not None:
                        points_movie_map[sid] = mid
            for row in conn.execute("SELECT uid, shorts_id, reaction, updated_at FROM Shorts_Reactions").fetchall():
                uid = str(row["uid"] or "").strip()
                sid = _safe_pos_int(row["shorts_id"])
                if not uid or sid is None:
                    continue
                mid = shorts_to_movie.get(sid) or points_movie_map.get(sid)
                if mid is None:
                    continue
                reaction = int(row["reaction"] or 0)
                if reaction == 1:
                    etype = EventType.SHORT_LIKED
                elif reaction == -1:
                    etype = EventType.SHORT_DISLIKED
                else:
                    continue
                ts_raw = str(row["updated_at"] or "")
                _queue(uid, mid, etype, ts_raw, f"sh_react:{uid}:{sid}:{reaction}")
    finally:
        conn.close()

    if not candidates:
        return summary

    # Отсеиваем уже импортированные `source_key` до открытия write-транзакции
    already = repo.existing_source_keys(rec_session, [c["source_key"] for c in candidates])
    fresh = [c for c in candidates if c["source_key"] not in already]
    summary.skipped_existing = len(candidates) - len(fresh)
    if not fresh:
        return summary

    fresh.sort(key=lambda e: e["created_at"])
    inserted = repo.insert_events_bulk(rec_session, fresh)
    rec_session.commit()

    # Считаем разбивку по типам для прозрачного отчёта
    for ev in fresh:
        et = ev["event_type"]
        if et == EventType.FAVORITE_ADDED.value:
            summary.favorites_added += 1
        elif et == EventType.WATCH_LATER_ADDED.value:
            summary.watch_later_added += 1
        elif et == EventType.COMPLETED.value:
            summary.completed_added += 1
        elif et == EventType.ACTIVE_VIEW.value:
            summary.active_views_added += 1
        elif et == EventType.EARLY_EXIT.value:
            summary.early_exits_added += 1
        elif et == EventType.SHORT_SAVED.value:
            summary.shorts_saved_added += 1
        elif et in (EventType.SHORT_LIKED.value, EventType.SHORT_DISLIKED.value):
            summary.shorts_reactions_added += 1
    summary.total_inserted = inserted if inserted >= 0 else len(fresh)
    log.debug("Синхронизация users.db завершена: %s", summary.to_dict())
    return summary

"""Асинхронный модульный адаптер ответов и медиа для Android-приложения Bochflix.

Содержит DTO-схемы, чистую сериализацию и неблокирующие async-функции
(SQLite read-only и файловые проверки выполняются через asyncio.to_thread).
"""

from __future__ import annotations

import asyncio
import hashlib
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Literal, Mapping, Optional, Sequence, Tuple, Union
from urllib.parse import urljoin, urlsplit

from pydantic import BaseModel

from auth.config import AuthSettings
from backend.utils.category_parser import parse_category_ids

from .db import (
    EpisodeNotFoundError,
    MovieNotFoundError,
    UserNotFoundError,
    open_connection,
)

SectionType = Literal["films", "series"]

# Атрибуция демонстрационных роликов из прежней версии Android-приложения.
DEMO_CREDITS: Dict[str, Tuple[str, str, str]] = {
    "RVR001": (
        "Cpinto23",
        "CC BY-SA 4.0",
        "https://commons.wikimedia.org/wiki/File:Beaverhead-River-Drone-Shot.webm",
    ),
    "RVR002": (
        "Karli Melder (KarliCartoons/Ninoru)",
        "CC BY 3.0",
        "https://commons.wikimedia.org/wiki/File:Karli_Melder_-_River_Adventure_(2014).webm",
    ),
}


class InvalidEpisodeQueryError(Exception):
    """Указан только season или только episode вместо полной пары."""


class VideoFileNotFoundError(Exception):
    """Запрошенный видеофайл отсутствует либо путь выходит за пределы каталога video."""


class MobileProfileResponse(BaseModel):
    """Профиль Android с детерминированным идентификатором владельца загрузок."""

    id: str
    name: str
    role: str


class AndroidFilmItem(BaseModel):
    """Карточка фильма или серии в camelCase-формате Android-клиента."""

    id: int
    pnr: str
    title: str
    description: str
    year: int
    genre: str
    duration: str
    rating: Union[float, int]
    posterUrl: str
    videoUrl: str
    creator: str
    license: str
    sourceUrl: str
    season: Optional[int] = None
    episode: Optional[int] = None
    episodeTitle: Optional[str] = None


def compute_android_owner_id(uid: str) -> str:
    """Формирует стабильный SHA-256 идентификатор владельца локальных загрузок Android."""
    return hashlib.sha256(f"bochflix-android:{uid}".encode("utf-8")).hexdigest()


def build_media_url(base_url: str, path: Optional[str]) -> str:
    """Нормализует относительный путь ресурса и возвращает абсолютный URL."""
    if not path:
        return ""
    normalized = path
    if normalized.startswith("../IMAGES/"):
        normalized = "/images/" + normalized.removeprefix("../IMAGES/")
    return urljoin(base_url, normalized)


def normalize_video_path(raw_video: Optional[str]) -> str:
    """Перенаправляет локальные пути /media/video/ на защищённый маршрут /movie/video/."""
    if not raw_video:
        return ""
    if not urlsplit(raw_video).netloc and raw_video.startswith("/media/video/"):
        return "/movie/video/" + raw_video.removeprefix("/media/video/")
    return raw_video


def serialize_android_film(
    movie: Mapping[str, Any],
    base_url: str,
    categories: Mapping[int, str],
    episode: Optional[Mapping[str, Any]] = None,
) -> AndroidFilmItem:
    """Преобразует запись фильма (и опционально серии) в DTO Android-приложения."""
    is_series = bool(movie.get("is_series"))
    raw_video = "" if is_series else (movie.get("movie_page_url") or "")
    if episode is not None:
        raw_video = episode.get("video_url") or ""
    video = normalize_video_path(raw_video)

    pnr = str(movie.get("pnr") or "")
    creator, license_name, source = DEMO_CREDITS.get(pnr, ("", "", ""))
    cids = parse_category_ids(movie.get("category_ids"))
    genre = " · ".join(categories[cid] for cid in cids if cid in categories)

    raw_rating = movie.get("rating")
    rating: Union[float, int] = raw_rating if raw_rating is not None else 0

    duration = (episode.get("duration") if episode is not None else movie.get("duration")) or ""

    return AndroidFilmItem(
        id=int(movie["id"]),
        pnr=pnr,
        title=str(movie.get("title") or ""),
        description=str(movie.get("plot") or movie.get("description") or ""),
        year=int(movie["year"]) if movie.get("year") is not None else 0,
        genre=genre,
        duration=str(duration),
        rating=rating,
        posterUrl=build_media_url(base_url, movie.get("poster_url")),
        videoUrl=build_media_url(base_url, video),
        creator=creator,
        license=license_name,
        sourceUrl=source,
        season=int(episode["season"]) if episode is not None else None,
        episode=int(episode["episode"]) if episode is not None else None,
        episodeTitle=episode.get("title") if episode is not None else None,
    )


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _load_category_names(mconn: sqlite3.Connection) -> Dict[int, str]:
    if not _table_exists(mconn, "categories"):
        return {}
    rows = mconn.execute("SELECT id, name FROM categories ORDER BY id ASC").fetchall()
    return {int(row["id"]): str(row["name"]) for row in rows if row["name"] is not None}


def _movies_select_clause(mconn: sqlite3.Connection) -> Tuple[str, bool]:
    """Строит SELECT-список колонок movies, устойчивый к отсутствию опциональных столбцов."""
    cols = {row["name"] for row in mconn.execute("PRAGMA table_info(movies)").fetchall()}
    has_is_series = "is_series" in cols

    def col_or_null(name: str, default_sql: str = "NULL") -> str:
        return name if name in cols else f"{default_sql} AS {name}"

    select_fields = ", ".join(
        [
            "id",
            col_or_null("pnr", "''"),
            col_or_null("title", "''"),
            col_or_null("description", "''"),
            col_or_null("plot", "NULL"),
            col_or_null("year", "NULL"),
            col_or_null("duration", "''"),
            col_or_null("rating", "NULL"),
            col_or_null("poster_url", "''"),
            col_or_null("movie_page_url", "''"),
            col_or_null("category_ids", "''"),
            col_or_null("is_series", "0"),
        ]
    )
    return select_fields, has_is_series


def _load_episodes_map(
    mconn: sqlite3.Connection, movie_ids: Sequence[int]
) -> Dict[int, List[Dict[str, Any]]]:
    if not movie_ids or not _table_exists(mconn, "episodes"):
        return {}
    ep_cols = {row["name"] for row in mconn.execute("PRAGMA table_info(episodes)").fetchall()}
    title_expr = "title" if "title" in ep_cols else "NULL AS title"
    duration_expr = "duration" if "duration" in ep_cols else "'' AS duration"
    placeholders = ",".join("?" for _ in movie_ids)
    rows = mconn.execute(
        f"""
        SELECT movie_id, season, episode, {title_expr}, {duration_expr}, video_url
        FROM episodes
        WHERE movie_id IN ({placeholders})
        ORDER BY movie_id ASC, season ASC, episode ASC
        """,
        tuple(int(mid) for mid in movie_ids),
    ).fetchall()

    grouped: Dict[int, List[Dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(int(row["movie_id"]), []).append(dict(row))
    return grouped


def _fetch_mobile_profile_sync(settings: AuthSettings, uid: str) -> MobileProfileResponse:
    users_db = Path(settings.USERS_DB_PATH)
    if not users_db.is_file():
        raise UserNotFoundError(f"User {uid} not found")
    with open_connection(users_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as conn:
        row = conn.execute(
            "SELECT Login, Role FROM Users WHERE UID = ?",
            (uid,),
        ).fetchone()
    if row is None:
        raise UserNotFoundError(f"User {uid} not found")
    return MobileProfileResponse(
        id=compute_android_owner_id(uid),
        name=str(row["Login"]),
        role=str(row["Role"]),
    )


def _fetch_films_sync(
    settings: AuthSettings,
    base_url: str,
    section: Optional[SectionType] = None,
) -> List[AndroidFilmItem]:
    movies_db = Path(settings.MOVIES_DB_PATH)
    if not movies_db.is_file():
        return []
    with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as mconn:
        if not _table_exists(mconn, "movies"):
            return []
        select_fields, has_is_series = _movies_select_clause(mconn)
        params: List[Any] = []
        where_clause = ""
        if section is not None:
            want_series = 1 if section == "series" else 0
            if has_is_series:
                where_clause = "WHERE COALESCE(is_series, 0) = ?"
                params.append(want_series)
            elif want_series == 1:
                return []

        movie_rows = [
            dict(row)
            for row in mconn.execute(
                f"SELECT {select_fields} FROM movies {where_clause} ORDER BY id ASC",
                tuple(params),
            ).fetchall()
        ]
        if not movie_rows:
            return []

        categories = _load_category_names(mconn)
        episodes_by_movie: Dict[int, List[Dict[str, Any]]] = {}
        if section != "films":
            series_ids = [int(m["id"]) for m in movie_rows if m.get("is_series")]
            episodes_by_movie = _load_episodes_map(mconn, series_ids)

    items: List[AndroidFilmItem] = []
    for movie in movie_rows:
        if movie.get("is_series"):
            episodes = episodes_by_movie.get(int(movie["id"])) or [None]
        else:
            episodes = [None]
        for episode in episodes:
            items.append(serialize_android_film(movie, base_url, categories, episode))
    return items


def _fetch_film_detail_sync(
    settings: AuthSettings,
    base_url: str,
    film_id: int,
    season: Optional[int] = None,
    episode: Optional[int] = None,
) -> AndroidFilmItem:
    movies_db = Path(settings.MOVIES_DB_PATH)
    if not movies_db.is_file():
        raise MovieNotFoundError(f"Movie {film_id} not found")
    with open_connection(movies_db, settings.SQLITE_BUSY_TIMEOUT_MS, readonly=True) as mconn:
        if not _table_exists(mconn, "movies"):
            raise MovieNotFoundError(f"Movie {film_id} not found")
        select_fields, _ = _movies_select_clause(mconn)
        movie_row = mconn.execute(
            f"SELECT {select_fields} FROM movies WHERE id = ?",
            (int(film_id),),
        ).fetchone()
        if movie_row is None:
            raise MovieNotFoundError(f"Movie {film_id} not found")

        movie = dict(movie_row)
        selected_episode: Optional[Dict[str, Any]] = None
        if season is not None and episode is not None:
            if not movie.get("is_series") or not _table_exists(mconn, "episodes"):
                raise EpisodeNotFoundError(f"Episode S{season}E{episode} not found for movie {film_id}")
            ep_cols = {row["name"] for row in mconn.execute("PRAGMA table_info(episodes)").fetchall()}
            title_expr = "title" if "title" in ep_cols else "NULL AS title"
            duration_expr = "duration" if "duration" in ep_cols else "'' AS duration"
            ep_row = mconn.execute(
                f"""
                SELECT movie_id, season, episode, {title_expr}, {duration_expr}, video_url
                FROM episodes
                WHERE movie_id = ? AND season = ? AND episode = ?
                """,
                (int(film_id), int(season), int(episode)),
            ).fetchone()
            if ep_row is None:
                raise EpisodeNotFoundError(f"Episode S{season}E{episode} not found for movie {film_id}")
            selected_episode = dict(ep_row)

        categories = _load_category_names(mconn)
    return serialize_android_film(movie, base_url, categories, selected_episode)


def _resolve_video_file_sync(media_dir: Path, file_path: str) -> Path:
    if not file_path or "\x00" in file_path:
        raise VideoFileNotFoundError("Invalid video path")
    video_dir = (Path(media_dir) / "video").resolve()
    target = (video_dir / file_path).resolve()
    if not target.is_relative_to(video_dir) or not target.is_file():
        raise VideoFileNotFoundError("Video not found")
    return target


async def get_mobile_profile(settings: AuthSettings, uid: str) -> MobileProfileResponse:
    """Асинхронно возвращает профиль пользователя для Android-приложения."""
    return await asyncio.to_thread(_fetch_mobile_profile_sync, settings, uid)


async def get_android_films(
    settings: AuthSettings,
    base_url: str,
    section: Optional[SectionType] = None,
) -> List[AndroidFilmItem]:
    """Асинхронно возвращает каталог фильмов/серий в формате Android-приложения."""
    return await asyncio.to_thread(_fetch_films_sync, settings, base_url, section)


async def get_android_film_detail(
    settings: AuthSettings,
    base_url: str,
    film_id: int,
    season: Optional[int] = None,
    episode: Optional[int] = None,
) -> AndroidFilmItem:
    """Асинхронно возвращает карточку фильма или конкретной серии для Android-приложения."""
    if (season is None) != (episode is None):
        raise InvalidEpisodeQueryError("Укажите сезон и номер серии")
    return await asyncio.to_thread(
        _fetch_film_detail_sync,
        settings,
        base_url,
        film_id,
        season,
        episode,
    )


async def resolve_android_video_path(media_dir: Path, file_path: str) -> Path:
    """Асинхронно и безопасно резолвит путь к защищённому видеофайлу."""
    return await asyncio.to_thread(_resolve_video_file_sync, media_dir, file_path)

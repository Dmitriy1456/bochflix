"""
Защищённые API-эндпоинты Admin Studio (/admin/api/*).

Все маршруты требуют двухуровневой авторизации администратора (`require_admin_elevated`),
CSRF-проверки для мутаций (`verify_csrf_origin`) и выставляют `Cache-Control: no-store`.
"""

import logging
import os
import re
import sqlite3
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Set, Tuple, Union

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

try:
    from auth.config import get_settings as get_auth_settings
    from auth.dependencies import require_admin_elevated, verify_csrf_origin
    from scripts.remux_to_monolithic import is_fragmented_mp4
    from user_data.shorts_db import (
        MovieNotFoundError as ShortsMovieNotFoundError,
        ShortNotFoundError,
        ShortPathExistsError,
        admin_create_short,
        admin_delete_short,
        admin_update_short_description,
        init_shorts_movies_db,
        invalidate_shorts_feed_cache,
    )
except ImportError:  # pragma: no cover
    raise

try:
    from ..config import settings
    from ..database import get_db
    from ..models import Category, Episode, Movie
    from ..schemas import slugify
    from ..services.media_pipeline import (
        MediaPipelineError,
        process_image_to_webp,
        process_video_to_monolithic,
        resolve_local_media_file,
        safe_unlink_media_path,
        sanitize_svg_icon,
    )
    from ..services.upload_manager import (
        MAX_CHUNK_BYTES,
        cleanup_stale_uploads,
        cleanup_upload,
        complete_upload,
        get_completed_upload_path,
        init_upload,
        write_chunk,
    )
    from ..utils.category_parser import parse_category_ids
    from ..utils.pnr import generate_pnr, is_valid_pnr
    from ..utils.rating_sync import extract_imdb_id, fetch_omdb_by_id, search_omdb, utc_now_iso
    from ..utils.search_engine import cascade_search_records, normalize_search_text, search_movies_cascade
    from ..utils.video_meta import normalize_duration_str, normalize_quality_str
except ImportError:
    from backend.config import settings
    from backend.database import get_db
    from backend.models import Category, Episode, Movie
    from backend.schemas import slugify
    from backend.services.media_pipeline import (
        MediaPipelineError,
        process_image_to_webp,
        process_video_to_monolithic,
        resolve_local_media_file,
        safe_unlink_media_path,
        sanitize_svg_icon,
    )
    from backend.services.upload_manager import (
        MAX_CHUNK_BYTES,
        cleanup_stale_uploads,
        cleanup_upload,
        complete_upload,
        get_completed_upload_path,
        init_upload,
        write_chunk,
    )
    from backend.utils.category_parser import parse_category_ids
    from backend.utils.pnr import generate_pnr, is_valid_pnr
    from backend.utils.rating_sync import extract_imdb_id, fetch_omdb_by_id, search_omdb, utc_now_iso
    from backend.utils.search_engine import cascade_search_records, normalize_search_text, search_movies_cascade
    from backend.utils.video_meta import normalize_duration_str, normalize_quality_str

logger = logging.getLogger("bochflix.admin_api")

SLOT_ALIASES = {
    "banner_desktop": "desktop",
    "banner_mobile": "mobile",
    "movie": "video",
}
ALLOWED_MOVIE_SLOTS = {"poster", "logo", "desktop", "mobile", "trailer", "video"}
IMAGE_MOVIE_SLOTS = {"poster", "logo", "desktop", "mobile"}
VIDEO_MOVIE_SLOTS = {"trailer", "video"}


def _canonical_slot_name(slot: str) -> str:
    cleaned = str(slot or "").strip().lower()
    return SLOT_ALIASES.get(cleaned, cleaned)


def _is_local_media_path(web_path: Optional[str]) -> bool:
    return bool(web_path and (web_path.startswith("/media/") or web_path.startswith("/movie/video/")))


def _set_no_store_header(response: Response) -> None:
    """Запрещает кэширование любых ответов админского API в браузере и прокси."""
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
    response.headers["Pragma"] = "no-cache"


router = APIRouter(
    tags=["Admin Studio"],
    dependencies=[
        Depends(require_admin_elevated),
        Depends(verify_csrf_origin),
        Depends(_set_no_store_header),
    ],
)


# ==============================================================================
# Вспомогательные функции
# ==============================================================================


def _media_root() -> Path:
    root = Path(settings.MEDIA_DIR).resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def _invalidate_recommendations_cache() -> None:
    try:
        from recommendations.router import get_service

        svc = get_service()
        if svc is not None:
            svc.cache.clear()
            svc.get_snapshot(force=True)
    except Exception:
        logger.debug("Recommendations cache invalidation skipped", exc_info=True)


def _get_effective_shorts_settings(db: Session):
    """Возвращает настройки БД для shorts_db.py, синхронизированные с активной SQLAlchemy сессией."""
    auth_cfg = get_auth_settings()
    try:
        db_file = str(db.get_bind().url.database or "")
    except Exception:
        db_file = ""
    if db_file and db_file != ":memory:":
        try:
            resolved_sa = Path(db_file).resolve()
            if resolved_sa != Path(auth_cfg.MOVIES_DB_PATH).resolve():
                return SimpleNamespace(
                    MOVIES_DB_PATH=resolved_sa,
                    USERS_DB_PATH=auth_cfg.USERS_DB_PATH,
                    ADMIN_DB_PATH=auth_cfg.ADMIN_DB_PATH,
                    SQLITE_BUSY_TIMEOUT_MS=auth_cfg.SQLITE_BUSY_TIMEOUT_MS,
                )
        except Exception:
            pass
    return auth_cfg


def _build_categories_lookup(db: Session) -> Dict[int, Category]:
    cats = db.query(Category).order_by(Category.id.asc()).all()
    return {c.id: c for c in cats}


def _strip_invalid_category_ids(db: Session, valid_cat_ids: Set[int]) -> None:
    """Удаляет несуществующие/удалённые ID из Movie.category_ids, не затрагивая Movie.category_tag."""
    movies = db.query(Movie).all()
    for m in movies:
        ids = parse_category_ids(m.category_ids, movie_info=f"id={m.id}")
        filtered = [cid for cid in ids if cid in valid_cat_ids]
        new_str = ",".join(str(cid) for cid in filtered)
        if new_str != (m.category_ids or ""):
            m.category_ids = new_str


def _normalize_pnr_or_400(raw_pnr: str) -> str:
    cleaned = (raw_pnr or "").strip().upper()
    if not is_valid_pnr(cleaned):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "ERR_INVALID_PNR",
                "stage": "validation",
                "message": "PNR должен состоять ровно из 6 символов (цифры 0-9 и согласные латинские буквы)",
                "retryable": False,
            },
        )
    return cleaned


def _looks_like_svg(path: Path) -> bool:
    try:
        head = path.read_bytes()[:512].lstrip().lower()
    except OSError:
        return False
    return head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in head)


def _safe_dir_size(directory: Path) -> int:
    if not directory.exists() or not directory.is_dir():
        return 0
    total = 0
    for root, _dirs, files in os.walk(directory):
        for fname in files:
            try:
                total += (Path(root) / fname).stat().st_size
            except OSError:
                pass
    return total


def _remove_empty_pnr_dirs(media_dir: Path, pnr: str) -> None:
    for sub in ("posters", "banners", "logos", "trailers", "movies", "video"):
        target = media_dir / sub / pnr
        if target.exists() and target.is_dir():
            for child in list(target.iterdir()):
                if child.is_dir():
                    try:
                        child.rmdir()
                    except OSError:
                        pass
            try:
                target.rmdir()
            except OSError:
                pass


def _raise_pipeline_http(exc: MediaPipelineError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=exc.to_detail())


def _apply_movie_media_slot(
    *,
    media_dir: Path,
    pnr: str,
    slot: str,
    upload_id: str,
    is_series: bool,
) -> Dict[str, Any]:
    """Обрабатывает завершённый upload_id и сохраняет медиафайл в целевую директорию media/."""
    canon_slot = _canonical_slot_name(slot)
    if canon_slot not in ALLOWED_MOVIE_SLOTS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "ERR_INVALID_SLOT", "stage": "validation", "message": f"Недопустимый слот: {slot}"},
        )
    if canon_slot == "video" and is_series:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "ERR_SERIES_MAIN_VIDEO",
                "stage": "validation",
                "message": "Для сериала видео загружается по сериям, а не в основной слот фильма",
            },
        )

    src_path = get_completed_upload_path(media_dir, upload_id, {canon_slot})

    if canon_slot in IMAGE_MOVIE_SLOTS:
        rel_map = {
            "poster": f"/media/posters/{pnr}_poster.webp",
            "desktop": f"/media/banners/{pnr}_desktop.webp",
            "mobile": f"/media/banners/{pnr}_mobile.webp",
            "logo": f"/media/logos/{pnr}_logo.webp",
        }
        web_path = rel_map[canon_slot]
        dst_path = media_dir / web_path.removeprefix("/media/")
        process_image_to_webp(src_path, dst_path, role=canon_slot)
        return {"slot": canon_slot, "web_path": web_path, "dst_path": dst_path, "meta": {}}

    # Видео (trailer / video)
    if canon_slot == "trailer":
        web_path = f"/media/trailers/{pnr}_trailer.mp4"
        dst_path = media_dir / "trailers" / f"{pnr}_trailer.mp4"
    else:
        web_path = f"/movie/video/{pnr}.mp4"
        dst_path = media_dir / "video" / f"{pnr}.mp4"
    vmeta = process_video_to_monolithic(src_path, dst_path)
    return {"slot": canon_slot, "web_path": web_path, "dst_path": dst_path, "meta": vmeta}


def _apply_slot_to_movie_model(movie: Movie, result: Dict[str, Any]) -> None:
    slot = result["slot"]
    web_path = result["web_path"]
    vmeta = result.get("meta") or {}
    if slot == "poster":
        movie.poster_url = web_path
    elif slot == "logo":
        movie.logo_url = web_path
    elif slot == "desktop":
        movie.banner = web_path
    elif slot == "mobile":
        movie.mobile_poster = web_path
    elif slot == "trailer":
        movie.trailer = web_path
    elif slot == "video":
        movie.movie_page_url = web_path
        if vmeta.get("duration_formatted"):
            movie.duration = normalize_duration_str(vmeta["duration_formatted"]) or movie.duration
        if vmeta.get("quality_label"):
            movie.quality = normalize_quality_str(vmeta["quality_label"]) or movie.quality


# ==============================================================================
# Pydantic схемы запросов
# ==============================================================================


class UploadInitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: str = Field(..., max_length=32)
    filename: str = Field(..., min_length=1, max_length=255)
    total_size: int = Field(..., gt=0)
    chunk_size: Optional[int] = Field(None, gt=0)
    pnr: Optional[str] = Field(None, max_length=16)


class AdminMovieCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    pnr: Optional[str] = Field(None, max_length=16)
    title: str = Field(..., min_length=1, max_length=255)
    original_title: Optional[str] = Field(None, max_length=255)
    description: Optional[str] = None
    plot: Optional[str] = None
    year: Optional[int] = Field(None, ge=1888, le=2100)
    rating: Optional[float] = Field(None, ge=0.0, le=10.0)
    imdb_id: Optional[str] = Field(None, max_length=32)
    quality: Optional[str] = Field("1080p", max_length=50)
    duration: Optional[str] = Field(None, max_length=50)
    is_series: bool = False
    category_tag: str = Field("none", pattern="^(none|new|popular|new_popular)$")
    category_ids: Union[List[int], str, None] = None
    uploads: Dict[str, str] = Field(default_factory=dict)


class AdminMoviePatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: Optional[str] = Field(None, min_length=1, max_length=255)
    original_title: Optional[str] = Field(None, max_length=255)
    description: Optional[str] = None
    plot: Optional[str] = None
    year: Optional[int] = Field(None, ge=1888, le=2100)
    rating: Optional[float] = Field(None, ge=0.0, le=10.0)
    imdb_id: Optional[str] = Field(None, max_length=32)
    quality: Optional[str] = Field(None, max_length=50)
    duration: Optional[str] = Field(None, max_length=50)
    is_series: Optional[bool] = None
    category_tag: Optional[str] = Field(None, pattern="^(none|new|popular|new_popular)$")
    category_ids: Union[List[int], str, None] = None
    rating_manual: Optional[bool] = None


class AdminMediaSlotBindRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    upload_id: str = Field(..., min_length=6, max_length=64)


class AdminEpisodeCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    season: int = Field(..., ge=1, le=200)
    episode: int = Field(..., ge=1, le=2000)
    title: Optional[str] = Field(None, max_length=255)
    duration: Optional[str] = Field(None, max_length=50)
    quality: Optional[str] = Field(None, max_length=50)
    upload_id: str = Field(..., min_length=6, max_length=64)


class AdminSyncRatingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    imdb_id: Optional[str] = Field(None, max_length=32)


class AdminCategoryCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(..., min_length=1, max_length=100)
    slug: Optional[str] = Field(None, max_length=100)
    upload_id: Optional[str] = Field(None, max_length=64)
    icon_path: Optional[str] = Field(None, max_length=255)
    movie_pnrs: Optional[List[str]] = None


class AdminCategoryUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    slug: Optional[str] = Field(None, max_length=100)
    upload_id: Optional[str] = Field(None, max_length=64)
    icon_path: Optional[str] = Field(None, max_length=255)
    clear_icon: bool = False
    movie_pnrs: Optional[List[str]] = None


class AdminShortCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    movie_pnr: Optional[str] = Field(None, max_length=16)
    movie_id: Optional[int] = Field(None, gt=0)
    description: str = Field("", max_length=2000)
    upload_id: str = Field(..., min_length=6, max_length=64)


class AdminShortPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str = Field(..., max_length=2000)


class AdminScanMp4Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    auto_remux: bool = False


# ==============================================================================
# 1. Chunked Upload Pipeline
# ==============================================================================


@router.post("/uploads/init", status_code=status.HTTP_201_CREATED)
async def admin_upload_init(body: UploadInitRequest):
    media_dir = _media_root()
    try:
        await run_in_threadpool(cleanup_stale_uploads, media_dir)
        session = await run_in_threadpool(
            init_upload,
            media_dir,
            role=body.role,
            filename=body.filename,
            total_size=body.total_size,
            chunk_size=body.chunk_size,
            pnr=body.pnr,
        )
        return session
    except MediaPipelineError as exc:
        _raise_pipeline_http(exc)


@router.put("/uploads/{upload_id}/chunk/{chunk_index}")
async def admin_upload_chunk(upload_id: str, chunk_index: int, request: Request):
    media_dir = _media_root()
    chunks: List[bytes] = []
    received = 0
    async for piece in request.stream():
        if not piece:
            continue
        received += len(piece)
        if received > MAX_CHUNK_BYTES:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail={
                    "code": "ERR_CHUNK_TOO_LARGE",
                    "stage": "upload",
                    "message": "Размер чанка превышает лимит 16 MiB",
                    "retryable": True,
                },
            )
        chunks.append(piece)

    data = b"".join(chunks)
    try:
        return await run_in_threadpool(write_chunk, media_dir, upload_id, chunk_index, data)
    except MediaPipelineError as exc:
        _raise_pipeline_http(exc)


@router.post("/uploads/{upload_id}/complete")
async def admin_upload_complete(upload_id: str):
    media_dir = _media_root()
    try:
        return await run_in_threadpool(complete_upload, media_dir, upload_id)
    except MediaPipelineError as exc:
        _raise_pipeline_http(exc)


# ==============================================================================
# 2. Фильмы и Сериалы
# ==============================================================================


@router.get("/movies")
def admin_list_movies(
    q: str = Query("", max_length=200),
    type: str = Query("all", pattern="^(all|movie|series)$"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    is_series_filter: Optional[bool] = None
    if type == "movie":
        is_series_filter = False
    elif type == "series":
        is_series_filter = True

    cleaned_q = q.strip()
    corrected_query: Optional[str] = None
    match_type = "none"

    if cleaned_q:
        ordered_ids: List[int] = []
        seen_ids: Set[int] = set()

        q_upper = cleaned_q.upper()
        q_lower = cleaned_q.lower()
        base_q = db.query(Movie.id)
        if is_series_filter is not None:
            base_q = base_q.filter(Movie.is_series == is_series_filter)

        id_filters = []
        if re.fullmatch(r"[A-Z0-9]{2,6}", q_upper):
            id_filters.append(Movie.pnr.ilike(f"%{q_upper}%"))
        if re.fullmatch(r"tt\d+", q_lower):
            id_filters.append(Movie.imdb_id.ilike(f"%{q_lower}%"))

        direct_id_rows: List[int] = []
        if id_filters:
            direct_id_rows = [
                row[0] for row in base_q.filter(or_(*id_filters)).order_by(Movie.id.desc()).limit(50).all()
            ]
            for mid in direct_id_rows:
                if mid not in seen_ids:
                    seen_ids.add(mid)
                    ordered_ids.append(mid)

        cascade_res = search_movies_cascade(
            db,
            cleaned_q,
            limit=max(limit + offset, 250),
            is_series=is_series_filter,
        )
        for srow in cascade_res.items:
            if srow.id not in seen_ids:
                seen_ids.add(srow.id)
                ordered_ids.append(srow.id)

        if direct_id_rows:
            corrected_query = None
            match_type = "direct"
        else:
            corrected_query = cascade_res.corrected_query
            match_type = cascade_res.match_type

        total = len(ordered_ids)
        page_ids = ordered_ids[offset : offset + limit]
        if page_ids:
            by_id = {m.id: m for m in db.query(Movie).filter(Movie.id.in_(page_ids)).all()}
            rows = [by_id[mid] for mid in page_ids if mid in by_id]
        else:
            rows = []
    else:
        query = db.query(Movie)
        if is_series_filter is not None:
            query = query.filter(Movie.is_series == is_series_filter)
        total = query.count()
        rows = query.order_by(Movie.id.desc()).offset(offset).limit(limit).all()

    lookup = _build_categories_lookup(db)
    media_dir = _media_root()

    items: List[Dict[str, Any]] = []
    for m in rows:
        d = m.to_dict(categories_lookup=lookup, include_episodes=True)
        local_video = resolve_local_media_file(m.movie_page_url, media_dir)
        d["video_file_exists"] = bool(local_video and local_video.exists()) if not m.is_series else len(m.episodes) > 0
        d["episodes_count"] = len(m.episodes or [])
        items.append(d)

    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "query": cleaned_q,
        "corrected_query": corrected_query,
        "match_type": match_type,
    }


@router.get("/movies/{pnr}")
def admin_get_movie(pnr: str, db: Session = Depends(get_db)):
    norm_pnr = _normalize_pnr_or_400(pnr)
    movie = db.query(Movie).filter(Movie.pnr == norm_pnr).first()
    if not movie:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_MOVIE_NOT_FOUND", "stage": "lookup", "message": f"Контент {norm_pnr} не найден"},
        )
    lookup = _build_categories_lookup(db)
    d = movie.to_dict(categories_lookup=lookup, include_episodes=True)
    d["episodes_count"] = len(movie.episodes or [])
    return d


@router.post("/movies", status_code=status.HTTP_201_CREATED)
async def admin_create_movie(body: AdminMovieCreateRequest, db: Session = Depends(get_db)):
    media_dir = _media_root()
    pnr = _normalize_pnr_or_400(body.pnr) if body.pnr else generate_pnr()

    while not body.pnr and db.query(Movie).filter(Movie.pnr == pnr).first():
        pnr = generate_pnr()

    if db.query(Movie).filter(Movie.pnr == pnr).first():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ERR_DUPLICATE_PNR",
                "stage": "validation",
                "message": f"PNR {pnr} уже существует в каталоге",
            },
        )

    title = body.title.strip()
    if not title:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "ERR_EMPTY_TITLE", "stage": "validation", "message": "Название обязательно"},
        )

    lookup = _build_categories_lookup(db)
    parsed_cids = [cid for cid in parse_category_ids(body.category_ids) if cid in lookup]
    cat_ids_str = ",".join(str(cid) for cid in parsed_cids)

    imdb_norm = extract_imdb_id(body.imdb_id) if body.imdb_id else None

    movie = Movie(
        pnr=pnr,
        title=title,
        original_title=(body.original_title or "").strip() or None,
        title_search=normalize_search_text(title),
        original_title_search=normalize_search_text(body.original_title),
        description=(body.description or "").strip(),
        plot=(body.plot or "").strip() or (body.description or "").strip() or None,
        year=body.year,
        rating=body.rating,
        imdb_id=imdb_norm,
        rating_manual=body.rating is not None,
        rating_updated_at=utc_now_iso() if body.rating is not None else None,
        quality=(normalize_quality_str(body.quality) if body.quality else None) or "1080p",
        duration=(normalize_duration_str(body.duration) if body.duration else None) or ("45 мин" if body.is_series else "0 мин"),
        poster_url="",
        banner="",
        mobile_poster="",
        movie_page_url="",
        is_series=bool(body.is_series),
        is_hero_banner=False,
        category_ids=cat_ids_str,
        category_tag=body.category_tag,
    )

    created_files: List[Path] = []
    consumed_uploads: List[str] = []

    try:
        for slot, upload_id in (body.uploads or {}).items():
            if not upload_id:
                continue
            res = await run_in_threadpool(
                _apply_movie_media_slot,
                media_dir=media_dir,
                pnr=pnr,
                slot=slot,
                upload_id=upload_id,
                is_series=bool(body.is_series),
            )
            created_files.append(res["dst_path"])
            consumed_uploads.append(upload_id)
            _apply_slot_to_movie_model(movie, res)

        db.add(movie)
        db.commit()
        db.refresh(movie)
    except MediaPipelineError as exc:
        db.rollback()
        for f in created_files:
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass
        _remove_empty_pnr_dirs(media_dir, pnr)
        _raise_pipeline_http(exc)
    except HTTPException:
        db.rollback()
        for f in created_files:
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass
        _remove_empty_pnr_dirs(media_dir, pnr)
        raise
    except Exception as exc:
        db.rollback()
        for f in created_files:
            try:
                f.unlink(missing_ok=True)
            except OSError:
                pass
        _remove_empty_pnr_dirs(media_dir, pnr)
        logger.exception("Ошибка создания фильма PNR=%s", pnr)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "ERR_MOVIE_CREATE",
                "stage": "database",
                "message": "Не удалось сохранить запись контента",
                "tech_details": str(exc),
            },
        ) from exc

    for uid in consumed_uploads:
        await run_in_threadpool(cleanup_upload, media_dir, uid)
    _invalidate_recommendations_cache()

    d = movie.to_dict(categories_lookup=lookup, include_episodes=True)
    d["episodes_count"] = len(movie.episodes or [])
    return d


@router.patch("/movies/{pnr}")
def admin_patch_movie(pnr: str, body: AdminMoviePatchRequest, db: Session = Depends(get_db)):
    norm_pnr = _normalize_pnr_or_400(pnr)
    movie = db.query(Movie).filter(Movie.pnr == norm_pnr).first()
    if not movie:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_MOVIE_NOT_FOUND", "stage": "lookup", "message": f"Контент {norm_pnr} не найден"},
        )

    lookup = _build_categories_lookup(db)
    data = body.model_dump(exclude_unset=True)

    if "title" in data and data["title"] is not None:
        cleaned = data["title"].strip()
        if not cleaned:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "ERR_EMPTY_TITLE", "stage": "validation", "message": "Название не может быть пустым"},
            )
        movie.title = cleaned
        movie.title_search = normalize_search_text(cleaned)

    if "original_title" in data:
        orig = (data["original_title"] or "").strip() or None
        movie.original_title = orig
        movie.original_title_search = normalize_search_text(orig)

    if "description" in data:
        movie.description = (data["description"] or "").strip() or None
    if "plot" in data:
        movie.plot = (data["plot"] or "").strip() or None
    if "year" in data:
        movie.year = data["year"]
    if "imdb_id" in data:
        movie.imdb_id = extract_imdb_id(data["imdb_id"]) if data["imdb_id"] else None
    if "quality" in data:
        movie.quality = normalize_quality_str(data["quality"]) if data["quality"] else movie.quality
    if "duration" in data:
        movie.duration = normalize_duration_str(data["duration"]) if data["duration"] else None
    if "is_series" in data and data["is_series"] is not None:
        movie.is_series = bool(data["is_series"])
    if "category_tag" in data and data["category_tag"] is not None:
        movie.category_tag = data["category_tag"]
    if "rating" in data:
        movie.rating = data["rating"]
        if data["rating"] is not None:
            movie.rating_updated_at = utc_now_iso()
            movie.rating_last_error = None
            if "rating_manual" not in data:
                movie.rating_manual = True
    if "rating_manual" in data and data["rating_manual"] is not None:
        movie.rating_manual = bool(data["rating_manual"])

    if "category_ids" in data:
        parsed_cids = [cid for cid in parse_category_ids(data["category_ids"]) if cid in lookup]
        movie.category_ids = ",".join(str(cid) for cid in parsed_cids)

    db.commit()
    db.refresh(movie)
    _invalidate_recommendations_cache()

    d = movie.to_dict(categories_lookup=lookup, include_episodes=True)
    d["episodes_count"] = len(movie.episodes or [])
    return d


@router.post("/movies/{pnr}/media/{slot}")
async def admin_upload_movie_media_slot(
    pnr: str,
    slot: str,
    body: AdminMediaSlotBindRequest,
    db: Session = Depends(get_db),
):
    norm_pnr = _normalize_pnr_or_400(pnr)
    movie = db.query(Movie).filter(Movie.pnr == norm_pnr).first()
    if not movie:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_MOVIE_NOT_FOUND", "stage": "lookup", "message": f"Контент {norm_pnr} не найден"},
        )

    canon_slot = _canonical_slot_name(slot)
    media_dir = _media_root()
    try:
        res = await run_in_threadpool(
            _apply_movie_media_slot,
            media_dir=media_dir,
            pnr=norm_pnr,
            slot=canon_slot,
            upload_id=body.upload_id,
            is_series=bool(movie.is_series),
        )
        old_val = {
            "poster": movie.poster_url,
            "logo": movie.logo_url,
            "desktop": movie.banner,
            "mobile": movie.mobile_poster,
            "trailer": movie.trailer,
            "video": movie.movie_page_url,
        }.get(canon_slot)
        if old_val and old_val != res["web_path"]:
            safe_unlink_media_path(old_val, media_dir)

        _apply_slot_to_movie_model(movie, res)
        db.commit()
        db.refresh(movie)
    except MediaPipelineError as exc:
        db.rollback()
        _raise_pipeline_http(exc)

    await run_in_threadpool(cleanup_upload, media_dir, body.upload_id)
    _invalidate_recommendations_cache()

    lookup = _build_categories_lookup(db)
    d = movie.to_dict(categories_lookup=lookup, include_episodes=True)
    d["episodes_count"] = len(movie.episodes or [])
    return d


@router.delete("/movies/{pnr}")
def admin_delete_movie(pnr: str, db: Session = Depends(get_db)):
    norm_pnr = _normalize_pnr_or_400(pnr)
    movie = db.query(Movie).filter(Movie.pnr == norm_pnr).first()
    if not movie:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_MOVIE_NOT_FOUND", "stage": "lookup", "message": f"Контент {norm_pnr} не найден"},
        )

    media_dir = _media_root()
    paths_to_unlink: List[Optional[str]] = [
        movie.poster_url,
        movie.banner,
        movie.mobile_poster,
        movie.logo_url,
        movie.trailer,
        movie.movie_page_url,
    ]
    for ep in list(movie.episodes or []):
        paths_to_unlink.append(ep.video_url)

    shorts_cfg = _get_effective_shorts_settings(db)
    short_paths: List[str] = []
    try:
        init_shorts_movies_db(shorts_cfg)
        conn = sqlite3.connect(str(shorts_cfg.MOVIES_DB_PATH), timeout=5.0)
        try:
            rows = conn.execute(
                "SELECT shorts_id, shorts_path FROM Shorts WHERE movie_id = ?",
                (movie.id,),
            ).fetchall()
            for _sid, spath in rows:
                if spath:
                    short_paths.append(spath)
            if rows:
                conn.execute("DELETE FROM Shorts WHERE movie_id = ?", (movie.id,))
                conn.commit()
        finally:
            conn.close()
    except Exception:
        logger.debug("Cleanup shorts on movie delete skipped", exc_info=True)

    movie_id = movie.id
    db.delete(movie)
    db.commit()

    removed_files = 0
    for web_path in paths_to_unlink + short_paths:
        if safe_unlink_media_path(web_path, media_dir):
            removed_files += 1
    _remove_empty_pnr_dirs(media_dir, norm_pnr)

    _invalidate_recommendations_cache()
    if short_paths:
        invalidate_shorts_feed_cache(shorts_cfg)

    return {
        "ok": True,
        "deleted_id": movie_id,
        "deleted_pnr": norm_pnr,
        "removed_files": removed_files,
        "removed_shorts": len(short_paths),
    }


# ==============================================================================
# 3. Серии (Episodes)
# ==============================================================================


@router.get("/movies/{pnr}/episodes")
def admin_list_episodes(pnr: str, db: Session = Depends(get_db)):
    norm_pnr = _normalize_pnr_or_400(pnr)
    movie = db.query(Movie).filter(Movie.pnr == norm_pnr).first()
    if not movie:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_MOVIE_NOT_FOUND", "stage": "lookup", "message": f"Контент {norm_pnr} не найден"},
        )
    eps = (
        db.query(Episode)
        .filter(Episode.movie_id == movie.id)
        .order_by(Episode.season.asc(), Episode.episode.asc())
        .all()
    )
    return {"pnr": norm_pnr, "movie_id": movie.id, "items": [e.to_dict() for e in eps]}


@router.post("/movies/{pnr}/episodes", status_code=status.HTTP_201_CREATED)
async def admin_create_episode(
    pnr: str,
    body: AdminEpisodeCreateRequest,
    db: Session = Depends(get_db),
):
    norm_pnr = _normalize_pnr_or_400(pnr)
    movie = db.query(Movie).filter(Movie.pnr == norm_pnr).first()
    if not movie:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_MOVIE_NOT_FOUND", "stage": "lookup", "message": f"Контент {norm_pnr} не найден"},
        )
    if not movie.is_series:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "ERR_NOT_A_SERIES",
                "stage": "validation",
                "message": "Серии можно добавлять только к контенту типа 'Сериал'",
            },
        )

    existing = (
        db.query(Episode)
        .filter(
            Episode.movie_id == movie.id,
            Episode.season == body.season,
            Episode.episode == body.episode,
        )
        .first()
    )
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ERR_EPISODE_EXISTS",
                "stage": "validation",
                "message": f"Серия S{body.season:02d}E{body.episode:02d} уже существует",
            },
        )

    media_dir = _media_root()
    dst_rel = f"/movie/video/{norm_pnr}_s{body.season:02d}e{body.episode:02d}.mp4"
    dst_path = media_dir / "video" / f"{norm_pnr}_s{body.season:02d}e{body.episode:02d}.mp4"

    try:
        src_path = get_completed_upload_path(media_dir, body.upload_id, {"video"})
        vmeta = await run_in_threadpool(process_video_to_monolithic, src_path, dst_path)
    except MediaPipelineError as exc:
        _raise_pipeline_http(exc)

    ep_duration = normalize_duration_str(body.duration) if body.duration else vmeta.get("duration_formatted")
    ep_quality = normalize_quality_str(body.quality) if body.quality else (vmeta.get("quality_label") or movie.quality or "1080p")
    ep_title = (body.title or "").strip() or f"Серия {body.episode}"

    ep = Episode(
        movie_id=movie.id,
        season=body.season,
        episode=body.episode,
        title=ep_title,
        duration=ep_duration,
        quality=ep_quality,
        video_url=dst_rel,
    )
    try:
        db.add(ep)
        db.commit()
        db.refresh(ep)
    except Exception as exc:
        db.rollback()
        dst_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={
                "code": "ERR_EPISODE_SAVE",
                "stage": "database",
                "message": "Не удалось сохранить серию",
                "tech_details": str(exc),
            },
        ) from exc

    await run_in_threadpool(cleanup_upload, media_dir, body.upload_id)
    _invalidate_recommendations_cache()
    return ep.to_dict()


@router.delete("/movies/{pnr}/episodes/{episode_id}")
def admin_delete_episode(pnr: str, episode_id: int, db: Session = Depends(get_db)):
    norm_pnr = _normalize_pnr_or_400(pnr)
    movie = db.query(Movie).filter(Movie.pnr == norm_pnr).first()
    if not movie:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_MOVIE_NOT_FOUND", "stage": "lookup", "message": f"Контент {norm_pnr} не найден"},
        )
    ep = db.query(Episode).filter(Episode.id == episode_id, Episode.movie_id == movie.id).first()
    if not ep:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_EPISODE_NOT_FOUND", "stage": "lookup", "message": "Серия не найдена"},
        )

    video_url = ep.video_url
    db.delete(ep)
    db.commit()

    media_dir = _media_root()
    removed = safe_unlink_media_path(video_url, media_dir)
    _remove_empty_pnr_dirs(media_dir, norm_pnr)
    _invalidate_recommendations_cache()
    return {"ok": True, "deleted_id": episode_id, "removed_file": removed}


# ==============================================================================
# 4. OMDb Поиск и Синхронизация рейтинга
# ==============================================================================


@router.get("/omdb/search")
async def admin_omdb_search(
    q: str = Query(..., min_length=1, max_length=200),
    year: Optional[int] = Query(None, ge=1888, le=2100),
):
    api_key = (settings.OMDB_API_KEY or "").strip()
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "ERR_OMDB_NO_KEY",
                "stage": "omdb",
                "message": "OMDB_API_KEY не настроен на сервере",
                "retryable": False,
            },
        )

    cleaned = q.strip()
    imdb_candidate = extract_imdb_id(cleaned)

    def _run_lookup():
        if imdb_candidate:
            res = fetch_omdb_by_id(
                imdb_candidate,
                api_key=api_key,
                api_url=settings.OMDB_API_URL,
                timeout_seconds=settings.RATING_HTTP_TIMEOUT_SECONDS,
            )
            if not res.ok:
                return {"results": [], "error": res.error, "status": res.status}
            return {
                "results": [
                    {
                        "imdb_id": res.imdb_id,
                        "title": res.title,
                        "year": res.year,
                        "rating": res.rating,
                        "plot": res.plot,
                        "item_type": res.item_type,
                    }
                ],
                "error": None,
                "status": res.status,
            }

        cands, err = search_omdb(
            cleaned,
            year=year,
            api_key=api_key,
            api_url=settings.OMDB_API_URL,
            timeout_seconds=settings.RATING_HTTP_TIMEOUT_SECONDS,
        )
        if err and not cands:
            return {"results": [], "error": err, "status": "error"}

        enriched = []
        for c in cands[:6]:
            detail = fetch_omdb_by_id(
                c.imdb_id,
                api_key=api_key,
                api_url=settings.OMDB_API_URL,
                timeout_seconds=settings.RATING_HTTP_TIMEOUT_SECONDS,
            )
            enriched.append(
                {
                    "imdb_id": c.imdb_id,
                    "title": detail.title or c.title,
                    "year": detail.year or c.year,
                    "rating": detail.rating,
                    "plot": detail.plot,
                    "item_type": detail.item_type or c.item_type,
                }
            )
        return {"results": enriched, "error": err, "status": "ok"}

    return await run_in_threadpool(_run_lookup)


@router.post("/movies/{pnr}/sync-rating")
async def admin_sync_movie_rating(
    pnr: str,
    body: Optional[AdminSyncRatingRequest] = None,
    db: Session = Depends(get_db),
):
    norm_pnr = _normalize_pnr_or_400(pnr)
    movie = db.query(Movie).filter(Movie.pnr == norm_pnr).first()
    if not movie:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_MOVIE_NOT_FOUND", "stage": "lookup", "message": f"Контент {norm_pnr} не найден"},
        )

    api_key = (settings.OMDB_API_KEY or "").strip()
    if not api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={
                "code": "ERR_OMDB_NO_KEY",
                "stage": "omdb",
                "message": "OMDB_API_KEY не настроен на сервере",
            },
        )

    override_imdb = extract_imdb_id(body.imdb_id) if (body and body.imdb_id) else None
    target_imdb = override_imdb or movie.imdb_id

    def _sync():
        if target_imdb:
            return fetch_omdb_by_id(
                target_imdb,
                api_key=api_key,
                api_url=settings.OMDB_API_URL,
                timeout_seconds=settings.RATING_HTTP_TIMEOUT_SECONDS,
            )
        query_title = (movie.original_title or movie.title or "").strip()
        cands, err = search_omdb(
            query_title,
            year=movie.year,
            api_key=api_key,
            api_url=settings.OMDB_API_URL,
            timeout_seconds=settings.RATING_HTTP_TIMEOUT_SECONDS,
        )
        if not cands:
            return SimpleNamespace(ok=False, error=err or "Не найдено в OMDb", imdb_id=None, rating=None, year=None, plot=None)
        return fetch_omdb_by_id(
            cands[0].imdb_id,
            api_key=api_key,
            api_url=settings.OMDB_API_URL,
            timeout_seconds=settings.RATING_HTTP_TIMEOUT_SECONDS,
        )

    res = await run_in_threadpool(_sync)
    if not res.ok:
        movie.rating_last_error = res.error or "OMDb lookup failed"
        movie.rating_updated_at = utc_now_iso()
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={
                "code": "ERR_OMDB_SYNC_FAILED",
                "stage": "omdb",
                "message": movie.rating_last_error,
                "retryable": True,
            },
        )

    if res.imdb_id:
        movie.imdb_id = res.imdb_id
    if res.rating is not None:
        movie.rating = res.rating
        movie.rating_manual = False
    if res.year and not movie.year:
        movie.year = res.year
    if res.plot and not movie.plot:
        movie.plot = res.plot
    movie.rating_last_error = None
    movie.rating_updated_at = utc_now_iso()
    db.commit()
    db.refresh(movie)
    _invalidate_recommendations_cache()

    lookup = _build_categories_lookup(db)
    return movie.to_dict(categories_lookup=lookup, include_episodes=True)


# ==============================================================================
# 5. Категории (CRUD + привязка фильмов)
# ==============================================================================


def _validate_preset_icon_path(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    s = raw.strip()
    if re.fullmatch(r"/images/icons/[a-zA-Z0-9_.-]+\.(?:svg|webp|png)", s):
        return s
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={"code": "ERR_INVALID_ICON_PATH", "stage": "validation", "message": "Некорректный путь пресета иконки"},
    )


def _process_category_icon(media_dir: Path, slug: str, upload_id: str) -> Tuple[str, Path]:
    src_path = get_completed_upload_path(media_dir, upload_id, {"icon"})
    if _looks_like_svg(src_path):
        web_path = f"/media/categories/{slug}.svg"
        dst_path = media_dir / web_path.removeprefix("/media/")
        sanitize_svg_icon(src_path, dst_path)
    else:
        web_path = f"/media/categories/{slug}.webp"
        dst_path = media_dir / web_path.removeprefix("/media/")
        process_image_to_webp(src_path, dst_path, role="icon")
    return web_path, dst_path


def _sync_category_movies_assignment(db: Session, cat_id: int, target_pnrs: Set[str], valid_cat_ids: Set[int]) -> None:
    movies = db.query(Movie).all()
    for m in movies:
        ids = set(parse_category_ids(m.category_ids, movie_info=f"id={m.id}"))
        in_target = m.pnr.upper() in target_pnrs
        changed = False
        if in_target and cat_id not in ids:
            ids.add(cat_id)
            changed = True
        elif not in_target and cat_id in ids:
            ids.discard(cat_id)
            changed = True
        if changed:
            sorted_ids = sorted(cid for cid in ids if cid in valid_cat_ids)
            m.category_ids = ",".join(str(cid) for cid in sorted_ids)


@router.get("/categories")
def admin_list_categories(
    q: str = Query("", max_length=200),
    db: Session = Depends(get_db),
):
    cats = db.query(Category).order_by(Category.id.asc()).all()
    movies = db.query(Movie).all()
    counts: Dict[int, int] = {c.id: 0 for c in cats}
    cat_movie_pnrs: Dict[int, List[str]] = {c.id: [] for c in cats}

    for m in movies:
        for cid in parse_category_ids(m.category_ids, movie_info=f"id={m.id}"):
            if cid in counts:
                counts[cid] += 1
                cat_movie_pnrs[cid].append(m.pnr)

    items = []
    for c in cats:
        d = c.to_dict()
        d["movies_count"] = counts.get(c.id, 0)
        d["movie_pnrs"] = cat_movie_pnrs.get(c.id, [])
        items.append(d)

    cleaned_q = q.strip()
    corrected_query: Optional[str] = None
    match_type = "none"
    if cleaned_q:
        items, corrected_query, match_type = cascade_search_records(
            items,
            cleaned_q,
            lambda c: [c.get("name"), c.get("slug")],
        )

    return {
        "items": items,
        "total": len(items),
        "query": cleaned_q,
        "corrected_query": corrected_query,
        "match_type": match_type,
    }


@router.post("/categories", status_code=status.HTTP_201_CREATED)
async def admin_create_category(body: AdminCategoryCreateRequest, db: Session = Depends(get_db)):
    name = body.name.strip()
    if not name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "ERR_EMPTY_CATEGORY_NAME", "stage": "validation", "message": "Название категории обязательно"},
        )

    cleaned_slug = re.sub(r"[^a-z0-9_-]", "", (body.slug or "").strip().lower()) or slugify(name)

    dup = db.query(Category).filter(or_(Category.name == name, Category.slug == cleaned_slug)).first()
    if dup:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ERR_CATEGORY_EXISTS",
                "stage": "validation",
                "message": "Категория с таким названием или slug уже существует",
            },
        )

    media_dir = _media_root()
    created_icon: Optional[Path] = None
    icon_web_path: Optional[str] = None

    if body.upload_id:
        try:
            icon_web_path, created_icon = await run_in_threadpool(
                _process_category_icon, media_dir, cleaned_slug, body.upload_id
            )
        except MediaPipelineError as exc:
            _raise_pipeline_http(exc)
    elif body.icon_path:
        icon_web_path = _validate_preset_icon_path(body.icon_path)

    cat = Category(name=name, slug=cleaned_slug, icon_path=icon_web_path)
    try:
        db.add(cat)
        db.flush()
        if body.movie_pnrs is not None:
            targets = {p.strip().upper() for p in body.movie_pnrs if p and p.strip()}
            valid_ids = {c.id for c in db.query(Category.id).all()}
            _sync_category_movies_assignment(db, cat.id, targets, valid_ids)
        db.commit()
        db.refresh(cat)
    except Exception as exc:
        db.rollback()
        if created_icon:
            created_icon.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "ERR_CATEGORY_SAVE", "stage": "database", "message": "Ошибка создания категории", "tech_details": str(exc)},
        ) from exc

    if body.upload_id:
        await run_in_threadpool(cleanup_upload, media_dir, body.upload_id)
    _invalidate_recommendations_cache()

    movies = db.query(Movie).all()
    attached_pnrs = [
        m.pnr for m in movies if cat.id in parse_category_ids(m.category_ids, movie_info=f"id={m.id}")
    ]
    d = cat.to_dict()
    d["movies_count"] = len(attached_pnrs)
    d["movie_pnrs"] = attached_pnrs
    return d


@router.put("/categories/{cat_id}")
async def admin_update_category(cat_id: int, body: AdminCategoryUpdateRequest, db: Session = Depends(get_db)):
    cat = db.query(Category).filter(Category.id == cat_id).first()
    if not cat:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_CATEGORY_NOT_FOUND", "stage": "lookup", "message": "Категория не найдена"},
        )

    new_name = body.name.strip() if body.name is not None else cat.name
    if not new_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "ERR_EMPTY_CATEGORY_NAME", "stage": "validation", "message": "Название не может быть пустым"},
        )

    if body.slug is not None:
        new_slug = re.sub(r"[^a-z0-9_-]", "", body.slug.strip().lower()) or slugify(new_name)
    elif body.name is not None and not cat.slug:
        new_slug = slugify(new_name)
    else:
        new_slug = cat.slug or slugify(new_name)

    dup = (
        db.query(Category)
        .filter(Category.id != cat_id, or_(Category.name == new_name, Category.slug == new_slug))
        .first()
    )
    if dup:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "ERR_CATEGORY_EXISTS",
                "stage": "validation",
                "message": "Другая категория уже использует это имя или slug",
            },
        )

    media_dir = _media_root()
    old_icon = cat.icon_path
    new_icon_path: Optional[str] = old_icon
    created_icon: Optional[Path] = None

    if body.upload_id:
        try:
            new_icon_path, created_icon = await run_in_threadpool(
                _process_category_icon, media_dir, new_slug, body.upload_id
            )
        except MediaPipelineError as exc:
            _raise_pipeline_http(exc)
    elif body.clear_icon:
        new_icon_path = None
    elif body.icon_path is not None:
        new_icon_path = _validate_preset_icon_path(body.icon_path)

    cat.name = new_name
    cat.slug = new_slug
    cat.icon_path = new_icon_path

    try:
        db.flush()
        if body.movie_pnrs is not None:
            targets = {p.strip().upper() for p in body.movie_pnrs if p and p.strip()}
            valid_ids = {c.id for c in db.query(Category.id).all()}
            _sync_category_movies_assignment(db, cat.id, targets, valid_ids)
        db.commit()
        db.refresh(cat)
    except Exception as exc:
        db.rollback()
        if created_icon and str(new_icon_path) != str(old_icon):
            created_icon.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "ERR_CATEGORY_UPDATE", "stage": "database", "message": "Ошибка обновления категории", "tech_details": str(exc)},
        ) from exc

    if body.upload_id:
        await run_in_threadpool(cleanup_upload, media_dir, body.upload_id)
    if old_icon and old_icon != cat.icon_path:
        other_uses = db.query(Category).filter(Category.id != cat_id, Category.icon_path == old_icon).first()
        if not other_uses:
            safe_unlink_media_path(old_icon, media_dir)

    _invalidate_recommendations_cache()

    movies = db.query(Movie).all()
    attached_pnrs = [
        m.pnr for m in movies if cat.id in parse_category_ids(m.category_ids, movie_info=f"id={m.id}")
    ]
    d = cat.to_dict()
    d["movies_count"] = len(attached_pnrs)
    d["movie_pnrs"] = attached_pnrs
    return d


@router.delete("/categories/{cat_id}")
def admin_delete_category(cat_id: int, db: Session = Depends(get_db)):
    cat = db.query(Category).filter(Category.id == cat_id).first()
    if not cat:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_CATEGORY_NOT_FOUND", "stage": "lookup", "message": "Категория не найдена"},
        )

    old_icon = cat.icon_path
    db.delete(cat)
    db.flush()
    valid_ids = {c.id for c in db.query(Category.id).all()}
    _strip_invalid_category_ids(db, valid_ids)
    db.commit()

    media_dir = _media_root()
    if old_icon:
        other_uses = db.query(Category).filter(Category.icon_path == old_icon).first()
        if not other_uses:
            safe_unlink_media_path(old_icon, media_dir)

    _invalidate_recommendations_cache()
    return {"ok": True, "deleted_id": cat_id}


# ==============================================================================
# 6. КиноШортсы (Shorts + description + remux)
# ==============================================================================


@router.get("/shorts")
def admin_list_shorts(q: str = Query("", max_length=200), db: Session = Depends(get_db)):
    shorts_cfg = _get_effective_shorts_settings(db)
    init_shorts_movies_db(shorts_cfg)
    media_dir = _media_root()

    conn = sqlite3.connect(str(shorts_cfg.MOVIES_DB_PATH), timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT s.shorts_id, s.movie_id, s.shorts_path, COALESCE(s.description, '') AS description, s.created_at,
                   m.pnr, m.title AS movie_title, COALESCE(m.original_title, '') AS original_title, m.poster_url
            FROM Shorts s
            JOIN Movies m ON m.id = s.movie_id
            ORDER BY s.shorts_id DESC
            """
        ).fetchall()
    finally:
        conn.close()

    raw_items: List[Dict[str, Any]] = []
    for r in rows:
        sid = int(r["shorts_id"])
        raw_items.append(
            {
                "id": sid,
                "shorts_id": sid,
                "movie_id": int(r["movie_id"]),
                "pnr": r["pnr"] or "",
                "movie_title": r["movie_title"] or "",
                "original_title": r["original_title"] or "",
                "poster_url": r["poster_url"],
                "shorts_path": r["shorts_path"],
                "description": r["description"] or "",
                "created_at": r["created_at"],
            }
        )

    q_clean = q.strip()
    corrected_query: Optional[str] = None
    match_type = "none"
    if q_clean:
        raw_items, corrected_query, match_type = cascade_search_records(
            raw_items,
            q_clean,
            lambda s: [
                s["movie_title"],
                s["original_title"],
                s["pnr"],
                s["description"],
                s["shorts_path"],
            ],
        )

    items: List[Dict[str, Any]] = []
    for entry in raw_items:
        local_file = resolve_local_media_file(entry["shorts_path"], media_dir)
        video_status = "missing"
        file_size = 0
        if local_file and local_file.exists():
            try:
                file_size = local_file.stat().st_size
                is_frag, _has_fs = is_fragmented_mp4(str(local_file))
                video_status = "fragmented" if is_frag else "ready"
            except Exception:
                video_status = "error"

        items.append({**entry, "video_status": video_status, "file_size": file_size})

    return {
        "items": items,
        "total": len(items),
        "query": q_clean,
        "corrected_query": corrected_query,
        "match_type": match_type,
    }


@router.post("/shorts", status_code=status.HTTP_201_CREATED)
async def admin_create_short_endpoint(body: AdminShortCreateRequest, db: Session = Depends(get_db)):
    movie: Optional[Movie] = None
    if body.movie_pnr:
        norm_pnr = _normalize_pnr_or_400(body.movie_pnr)
        movie = db.query(Movie).filter(Movie.pnr == norm_pnr).first()
    elif body.movie_id:
        movie = db.query(Movie).filter(Movie.id == body.movie_id).first()
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "ERR_MOVIE_REQUIRED", "stage": "validation", "message": "Укажите PNR или ID фильма"},
        )

    if not movie:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_MOVIE_NOT_FOUND", "stage": "lookup", "message": "Привязанный фильм не найден"},
        )

    media_dir = _media_root()
    shorts_cfg = _get_effective_shorts_settings(db)
    init_shorts_movies_db(shorts_cfg)

    dst_rel = f"/media/shorts/sh_{movie.pnr}_{uuid.uuid4().hex[:8]}.mp4"
    dst_path = media_dir / dst_rel.removeprefix("/media/")

    try:
        src_path = get_completed_upload_path(media_dir, body.upload_id, {"short"})
        await run_in_threadpool(process_video_to_monolithic, src_path, dst_path)
    except MediaPipelineError as exc:
        _raise_pipeline_http(exc)

    try:
        created = admin_create_short(
            shorts_cfg,
            movie_id=movie.id,
            shorts_path=dst_rel,
            media_dir=media_dir,
            description=body.description.strip(),
        )
    except (ShortsMovieNotFoundError, ShortPathExistsError, ValueError) as exc:
        dst_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "ERR_SHORT_CREATE", "stage": "database", "message": str(exc)},
        ) from exc
    except Exception as exc:
        dst_path.unlink(missing_ok=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail={"code": "ERR_SHORT_CREATE", "stage": "database", "message": str(exc)},
        ) from exc

    await run_in_threadpool(cleanup_upload, media_dir, body.upload_id)

    sid = int(created["shorts_id"])
    spath = created["video_url"]
    return {
        "id": sid,
        "shorts_id": sid,
        "movie_id": movie.id,
        "pnr": movie.pnr,
        "movie_title": movie.title,
        "poster_url": movie.poster_url,
        "shorts_path": spath,
        "description": created.get("description", ""),
        "created_at": created.get("created_at"),
        "video_status": "ready",
        "file_size": dst_path.stat().st_size if dst_path.exists() else 0,
    }


@router.patch("/shorts/{shorts_id}")
def admin_update_short_endpoint(shorts_id: int, body: AdminShortPatchRequest, db: Session = Depends(get_db)):
    shorts_cfg = _get_effective_shorts_settings(db)
    init_shorts_movies_db(shorts_cfg)
    try:
        updated = admin_update_short_description(shorts_cfg, shorts_id, body.description)
    except ShortNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_SHORT_NOT_FOUND", "stage": "lookup", "message": str(exc)},
        ) from exc
    return updated


@router.post("/shorts/{shorts_id}/remux")
async def admin_remux_short_endpoint(shorts_id: int, db: Session = Depends(get_db)):
    shorts_cfg = _get_effective_shorts_settings(db)
    init_shorts_movies_db(shorts_cfg)
    media_dir = _media_root()

    conn = sqlite3.connect(str(shorts_cfg.MOVIES_DB_PATH), timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT shorts_id, shorts_path FROM Shorts WHERE shorts_id = ?", (shorts_id,)).fetchone()
    finally:
        conn.close()

    if not row:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_SHORT_NOT_FOUND", "stage": "lookup", "message": "Шортс не найден"},
        )

    local_file = resolve_local_media_file(row["shorts_path"], media_dir)
    if not local_file or not local_file.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={
                "code": "ERR_MISSING_SHORT",
                "stage": "remux",
                "message": "Файл видео шортса отсутствует на диске",
            },
        )

    tmp_dst = local_file.with_name(f".remux_{uuid.uuid4().hex[:8]}.mp4")
    try:
        await run_in_threadpool(process_video_to_monolithic, local_file, tmp_dst)
        os.replace(str(tmp_dst), str(local_file))
    except MediaPipelineError as exc:
        tmp_dst.unlink(missing_ok=True)
        _raise_pipeline_http(exc)

    invalidate_shorts_feed_cache(shorts_cfg)
    return {
        "ok": True,
        "id": shorts_id,
        "shorts_id": shorts_id,
        "video_status": "ready",
        "file_size": local_file.stat().st_size,
    }


@router.delete("/shorts/{shorts_id}")
def admin_delete_short_endpoint(shorts_id: int, db: Session = Depends(get_db)):
    shorts_cfg = _get_effective_shorts_settings(db)
    init_shorts_movies_db(shorts_cfg)
    media_dir = _media_root()

    conn = sqlite3.connect(str(shorts_cfg.MOVIES_DB_PATH), timeout=5.0)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT shorts_path FROM Shorts WHERE shorts_id = ?", (shorts_id,)).fetchone()
    finally:
        conn.close()

    shorts_path = row["shorts_path"] if row else None

    try:
        admin_delete_short(shorts_cfg, shorts_id)
    except ShortNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "ERR_SHORT_NOT_FOUND", "stage": "lookup", "message": str(exc)},
        ) from exc

    removed = safe_unlink_media_path(shorts_path, media_dir)
    return {"ok": True, "deleted_id": shorts_id, "removed_file": removed}


# ==============================================================================
# 7. Система: реальное хранилище, реальные ошибки и диагностика
# ==============================================================================


@router.get("/system/overview")
def admin_system_overview(db: Session = Depends(get_db)):
    media_dir = _media_root()
    shorts_cfg = _get_effective_shorts_settings(db)
    init_shorts_movies_db(shorts_cfg)

    movies_bytes = _safe_dir_size(media_dir / "video") + _safe_dir_size(media_dir / "movies")
    trailers_bytes = _safe_dir_size(media_dir / "trailers")
    shorts_bytes = _safe_dir_size(media_dir / "shorts")
    images_bytes = (
        _safe_dir_size(media_dir / "posters")
        + _safe_dir_size(media_dir / "banners")
        + _safe_dir_size(media_dir / "logos")
        + _safe_dir_size(media_dir / "categories")
    )
    staging_bytes = _safe_dir_size(media_dir / ".staging")
    total_bytes = movies_bytes + trailers_bytes + shorts_bytes + images_bytes + staging_bytes

    errors: List[Dict[str, Any]] = []
    movies = db.query(Movie).order_by(Movie.id.desc()).all()
    categories = db.query(Category).order_by(Category.id.asc()).all()

    series_count = 0
    for m in movies:
        if m.is_series:
            series_count += 1
            eps = m.episodes or []
            if len(eps) == 0:
                errors.append(
                    {
                        "code": "WARN_EMPTY_SERIES",
                        "severity": "warning",
                        "target_type": "series",
                        "target_id": m.pnr,
                        "title": f"{m.title} ({m.pnr}): сериал без серий",
                        "message": "Добавьте хотя бы одну серию, чтобы сериал можно было воспроизвести.",
                    }
                )
            for ep in eps:
                ep_file = resolve_local_media_file(ep.video_url, media_dir)
                if _is_local_media_path(ep.video_url) and not (ep_file and ep_file.exists()):
                    errors.append(
                        {
                            "code": "ERR_MISSING_EPISODE_VIDEO",
                            "severity": "error",
                            "target_type": "episode",
                            "target_id": f"{m.pnr}:S{ep.season:02d}E{ep.episode:02d}",
                            "title": f"{m.title} S{ep.season:02d}E{ep.episode:02d}: файл отсутствует",
                            "message": f"Не найден файл {ep.video_url} на диске.",
                        }
                    )
        else:
            if _is_local_media_path(m.movie_page_url):
                vfile = resolve_local_media_file(m.movie_page_url, media_dir)
                if not (vfile and vfile.exists()):
                    errors.append(
                        {
                            "code": "ERR_MISSING_VIDEO",
                            "severity": "error",
                            "target_type": "movie",
                            "target_id": m.pnr,
                            "title": f"{m.title} ({m.pnr}): видеофайл отсутствует",
                            "message": f"Указанный путь {m.movie_page_url} не найден в хранилище.",
                        }
                    )
                else:
                    try:
                        is_frag, _ = is_fragmented_mp4(str(vfile))
                        if is_frag:
                            errors.append(
                                {
                                    "code": "ERR_FRAGMENTED_MP4",
                                    "severity": "warning",
                                    "target_type": "movie",
                                    "target_id": m.pnr,
                                    "title": f"{m.title} ({m.pnr}): фрагментированный MP4",
                                    "message": "Видеофайл содержит фрагменты fMP4 (moof) и требует пересборки.",
                                }
                            )
                    except Exception:
                        pass

        if m.rating_last_error:
            errors.append(
                {
                    "code": "ERR_OMDB_SYNC",
                    "severity": "warning",
                    "target_type": "movie",
                    "target_id": m.pnr,
                    "title": f"{m.title} ({m.pnr}): ошибка OMDb",
                    "message": m.rating_last_error,
                }
            )

    for c in categories:
        if c.icon_path and c.icon_path.startswith("/media/"):
            ifile = resolve_local_media_file(c.icon_path, media_dir)
            if not (ifile and ifile.exists()):
                errors.append(
                    {
                        "code": "ERR_MISSING_ICON",
                        "severity": "warning",
                        "target_type": "category",
                        "target_id": str(c.id),
                        "title": f"Категория «{c.name}»: иконка не найдена",
                        "message": f"Файл {c.icon_path} отсутствует на диске.",
                    }
                )

    shorts_count = 0
    try:
        conn = sqlite3.connect(str(shorts_cfg.MOVIES_DB_PATH), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            s_rows = conn.execute(
                """
                SELECT s.shorts_id, s.shorts_path, m.pnr, m.title
                FROM Shorts s
                LEFT JOIN Movies m ON m.id = s.movie_id
                """
            ).fetchall()
        finally:
            conn.close()
        shorts_count = len(s_rows)
        for sr in s_rows:
            sid = sr["shorts_id"]
            if not sr["pnr"]:
                errors.append(
                    {
                        "code": "ERR_ORPHAN_SHORT",
                        "severity": "error",
                        "target_type": "short",
                        "target_id": str(sid),
                        "title": f"Шортс #{sid}: фильм удалён",
                        "message": "Запись Shorts ссылается на несуществующий фильм.",
                    }
                )
            sfile = resolve_local_media_file(sr["shorts_path"], media_dir)
            if sr["shorts_path"] and sr["shorts_path"].startswith("/media/") and not (sfile and sfile.exists()):
                errors.append(
                    {
                        "code": "ERR_MISSING_SHORT",
                        "severity": "error",
                        "target_type": "short",
                        "target_id": str(sid),
                        "title": f"Шортс #{sid} ({sr['title'] or 'без названия'}): файл отсутствует",
                        "message": f"Файл {sr['shorts_path']} отсутствует на диске.",
                    }
                )
            elif sfile and sfile.exists():
                try:
                    is_frag, _ = is_fragmented_mp4(str(sfile))
                    if is_frag:
                        errors.append(
                            {
                                "code": "ERR_FRAGMENTED_MP4",
                                "severity": "warning",
                                "target_type": "short",
                                "target_id": str(sid),
                                "title": f"Шортс #{sid} ({sr['title'] or ''}): фрагментированный MP4",
                                "message": "Рекомендуется пересобрать (Remux) в монолитный MP4.",
                            }
                        )
                except Exception:
                    pass
    except Exception:
        logger.debug("Shorts scan skipped", exc_info=True)

    return {
        "storage": {
            "total_bytes": total_bytes,
            "movies_bytes": movies_bytes,
            "trailers_bytes": trailers_bytes,
            "shorts_bytes": shorts_bytes,
            "images_bytes": images_bytes,
            "staging_bytes": staging_bytes,
        },
        "errors": errors,
        "counts": {
            "movies": len(movies) - series_count,
            "series": series_count,
            "categories": len(categories),
            "shorts": shorts_count,
            "issues": len(errors),
        },
    }


@router.post("/system/fix-icons")
def admin_system_fix_icons(db: Session = Depends(get_db)):
    media_dir = _media_root()
    cats_dir = media_dir / "categories"
    categories = db.query(Category).order_by(Category.id.asc()).all()

    checked = 0
    updated = 0
    missing: List[Dict[str, Any]] = []

    for cat in categories:
        checked += 1
        current = resolve_local_media_file(cat.icon_path, media_dir) if cat.icon_path else None
        if current and current.exists():
            continue

        matched_web: Optional[str] = None
        if cat.slug and cats_dir.exists():
            for ext in ("webp", "svg", "png"):
                candidate = cats_dir / f"{cat.slug}.{ext}"
                if candidate.exists() and candidate.is_file():
                    matched_web = f"/media/categories/{cat.slug}.{ext}"
                    break

        if matched_web:
            cat.icon_path = matched_web
            updated += 1
        elif cat.icon_path and cat.icon_path.startswith("/media/"):
            missing.append({"id": cat.id, "name": cat.name, "broken_path": cat.icon_path})
            cat.icon_path = None
            updated += 1

    if updated > 0:
        db.commit()
        _invalidate_recommendations_cache()

    return {
        "ok": True,
        "checked": checked,
        "updated": updated,
        "cleared_broken": missing,
    }


@router.post("/system/scan-mp4")
async def admin_system_scan_mp4(
    body: Optional[AdminScanMp4Request] = None,
    db: Session = Depends(get_db),
):
    auto_remux = bool(body.auto_remux) if body else False
    media_dir = _media_root()
    shorts_cfg = _get_effective_shorts_settings(db)
    init_shorts_movies_db(shorts_cfg)

    targets: List[Dict[str, str]] = []
    for m in db.query(Movie).all():
        if not m.is_series and _is_local_media_path(m.movie_page_url):
            targets.append({"kind": "movie", "ref": m.pnr, "web_path": m.movie_page_url})
        if _is_local_media_path(m.trailer):
            targets.append({"kind": "trailer", "ref": m.pnr, "web_path": m.trailer})
        for ep in m.episodes or []:
            if _is_local_media_path(ep.video_url):
                targets.append({"kind": "episode", "ref": f"{m.pnr}:S{ep.season:02d}E{ep.episode:02d}", "web_path": ep.video_url})

    conn = sqlite3.connect(str(shorts_cfg.MOVIES_DB_PATH), timeout=5.0)
    try:
        for sid, spath in conn.execute("SELECT shorts_id, shorts_path FROM Shorts").fetchall():
            if spath and str(spath).startswith("/media/"):
                targets.append({"kind": "short", "ref": str(sid), "web_path": str(spath)})
    finally:
        conn.close()

    def _scan_all():
        scanned = 0
        ok_count = 0
        missing: List[Dict[str, str]] = []
        fragmented: List[Dict[str, str]] = []
        remuxed: List[Dict[str, str]] = []
        errors: List[Dict[str, str]] = []

        for t in targets:
            scanned += 1
            fpath = resolve_local_media_file(t["web_path"], media_dir)
            if not fpath or not fpath.exists():
                missing.append(t)
                continue
            try:
                is_frag, _has_fs = is_fragmented_mp4(str(fpath))
                if not is_frag:
                    ok_count += 1
                    continue
                fragmented.append(t)
                if auto_remux:
                    tmp_out = fpath.with_name(f".remux_{uuid.uuid4().hex[:8]}.mp4")
                    try:
                        process_video_to_monolithic(fpath, tmp_out)
                        os.replace(str(tmp_out), str(fpath))
                        remuxed.append(t)
                        ok_count += 1
                    except Exception as exc:
                        tmp_out.unlink(missing_ok=True)
                        errors.append({**t, "error": str(exc)})
            except Exception as exc:
                errors.append({**t, "error": str(exc)})

        return {
            "ok": len(missing) == 0 and len(errors) == 0 and (auto_remux or len(fragmented) == 0),
            "scanned": scanned,
            "healthy": ok_count,
            "missing": missing,
            "fragmented": fragmented,
            "remuxed": remuxed,
            "errors": errors,
        }

    result = await run_in_threadpool(_scan_all)
    if result["remuxed"]:
        invalidate_shorts_feed_cache(shorts_cfg)
    return result


@router.post("/system/check-db")
def admin_system_check_db(db: Session = Depends(get_db)):
    auth_cfg = get_auth_settings()
    shorts_cfg = _get_effective_shorts_settings(db)

    def _pragma_check(db_path: Path) -> Dict[str, Any]:
        if not db_path.exists():
            return {"exists": False, "ok": False, "result": "missing"}
        conn = sqlite3.connect(str(db_path), timeout=5.0)
        try:
            rows = [r[0] for r in conn.execute("PRAGMA quick_check(5)").fetchall()]
            is_ok = rows == ["ok"]
            return {"exists": True, "ok": is_ok, "result": "; ".join(rows)}
        except Exception as exc:
            return {"exists": True, "ok": False, "result": str(exc)}
        finally:
            conn.close()

    databases = {
        "cinema": _pragma_check(Path(shorts_cfg.MOVIES_DB_PATH)),
        "users": _pragma_check(Path(auth_cfg.USERS_DB_PATH)),
        "admin": _pragma_check(Path(auth_cfg.ADMIN_DB_PATH)),
    }

    valid_cat_ids = {c.id for c in db.query(Category.id).all()}
    broken_links: List[Dict[str, Any]] = []
    for m in db.query(Movie).all():
        if m.category_ids:
            tokens = [t.strip() for t in m.category_ids.split(",") if t.strip()]
            for tok in tokens:
                if not tok.isdigit() or int(tok) not in valid_cat_ids:
                    broken_links.append({"type": "movie_category", "pnr": m.pnr, "invalid_category_token": tok})

    all_ok = all(d["ok"] for d in databases.values() if d["exists"]) and len(broken_links) == 0
    return {
        "ok": all_ok,
        "databases": databases,
        "broken_links": broken_links,
    }

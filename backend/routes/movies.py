"""
Маршруты API для фильмов, категорий, каталога и промо-слайдера (FastAPI).
Архитектура строго из 2 таблиц (movies и categories), без промежуточных M2M-таблиц.

Реализует:
- GET /api/categories: непустые категории с фильмами (offset/limit). Пустые категории фильтруются!
- GET /api/catalog/categories: непустые категории каталога с fallback-иконками.
- GET /api/movies: выдача фильмов с фильтрацией по категории и флагу 'Новое и популярное'.
- GET /api/banners: промо-баннеры (is_hero_banner = True).
- POST/DELETE /api/movies: добавление и удаление фильмов.
- POST /api/categories: добавление новых категорий с валидацией дубликатов и генерацией slug.
"""

import sys
import logging
from pathlib import Path
from typing import List, Optional, Dict, Tuple
from fastapi import APIRouter, Depends, HTTPException, Path as PathParam, Query, status
from sqlalchemy import func
from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

BASE_DIR_PATH = Path(__file__).resolve().parent.parent.parent
if str(BASE_DIR_PATH) not in sys.path:
    sys.path.insert(0, str(BASE_DIR_PATH))

from auth.dependencies import require_admin_elevated, verify_csrf_origin

try:
    from ..database import get_db
    from ..models import Movie, Category, Episode, resolve_icon_url
    from ..schemas import (
        MovieCatalogItem,
        MovieBannerItem,
        MovieDetail,
        MovieCreate,
        MovieSearchItem,
        MovieSearchResponse,
        EpisodeRead,
        EpisodeCreate,
        CategoryRead,
        CategoryCreate,
        CategoryCatalogItem,
        CategoryWithMovies,
        slugify,
    )
    from ..utils.pnr import generate_pnr, is_valid_pnr
    from ..utils.category_parser import parse_category_ids, is_popular_category, format_category_ids
    from ..utils.search_engine import search_movies_cascade
except ImportError:
    from backend.database import get_db
    from backend.models import Movie, Category, Episode, resolve_icon_url
    from backend.schemas import (
        MovieCatalogItem,
        MovieBannerItem,
        MovieDetail,
        MovieCreate,
        MovieSearchItem,
        MovieSearchResponse,
        EpisodeRead,
        EpisodeCreate,
        CategoryRead,
        CategoryCreate,
        CategoryCatalogItem,
        CategoryWithMovies,
        slugify,
    )
    from backend.utils.pnr import generate_pnr, is_valid_pnr
    from backend.utils.category_parser import parse_category_ids, is_popular_category, format_category_ids
    from backend.utils.search_engine import search_movies_cascade

logger = logging.getLogger("bochflix.api")
router = APIRouter(tags=["Movies, Banners & Categories"])


def _rank_movies_for_guest_profile(db: Session, movies: List[Movie], mode: str) -> List[Movie]:
    """
    Применяет единый общий гостевой профиль рекомендаций (`cold_start`: популярность +
    анонимные хиты гостей + рейтинг IMDb + год выпуска OMDb + новизна) для GET-витрин
    Hero Banner и «Новое и популярное».
    При несовпадении БД (например, в unit-тестах на :memory:) или любой ошибке возвращает
    исходный порядок `id DESC` без проброса исключений.
    """
    if len(movies) <= 1:
        return movies
    try:
        from recommendations.service import get_service

        bind = db.get_bind()
        raw_db = getattr(getattr(bind, "url", None), "database", None) if bind is not None else None
        if not raw_db or raw_db == ":memory:":
            return movies
        svc = get_service()
        if svc._catalog_db_path is not None and Path(str(raw_db)).resolve() != svc._catalog_db_path:
            return movies
        ordered_ids = svc.rank_candidates(None, [m.id for m in movies], mode=mode)
        by_id = {m.id: m for m in movies}
        ranked = [by_id[mid] for mid in ordered_ids if mid in by_id]
        if len(ranked) == len(movies):
            return ranked
        seen = {m.id for m in ranked}
        return ranked + [m for m in movies if m.id not in seen]
    except Exception:
        logger.debug("Fallback на сортировку id DESC для mode=%s", mode, exc_info=True)
        return movies


def _generate_unique_pnr(db: Session, max_attempts: int = 50) -> str:
    """Генерирует PNR, которого еще нет в базе данных."""
    for _ in range(max_attempts):
        candidate = generate_pnr(6)
        exists = db.query(Movie.id).filter(Movie.pnr == candidate).first()
        if not exists:
            return candidate
    raise HTTPException(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        detail="Не удалось сгенерировать уникальный PNR после нескольких попыток",
    )


def _get_categories_ordered(db: Session) -> Tuple[List[Category], Dict[int, Category]]:
    """Выполняет одиночную выборку всех категорий на запрос."""
    cats = db.query(Category).order_by(Category.id.asc()).all()
    return cats, {c.id: c for c in cats}


def _get_categories_lookup(db: Session) -> Dict[int, Category]:
    """Возвращает кэш всех категорий по ID."""
    _, lookup = _get_categories_ordered(db)
    return lookup


def _generate_unique_slug(db: Session, base_slug: str, exclude_id: Optional[int] = None) -> str:
    """Генерирует уникальный slug, добавляя числовой суффикс при коллизии."""
    candidate = base_slug
    counter = 1
    while True:
        q = db.query(Category.id).filter(Category.slug == candidate)
        if exclude_id is not None:
            q = q.filter(Category.id != exclude_id)
        if not q.first():
            return candidate
        counter += 1
        candidate = f"{base_slug}-{counter}"


def get_or_create_category(
    db: Session,
    name: str,
    slug: Optional[str] = None,
    icon_path: Optional[str] = None,
    allow_local_copy: bool = True,
) -> Tuple[Category, bool]:
    """
    Поиск или создание категории:
    - Проверка дубликатов по имени без учета регистра (с полной поддержкой кириллицы).
    - Автоматическая генерация slug при необходимости.
    - Возвращает кортеж (Category, was_created: bool).
    """
    clean_name = name.strip()
    if not clean_name:
        raise ValueError("Название категории не может быть пустым")

    base_slug = slug or slugify(clean_name)
    all_cats = db.query(Category).all()

    # Сравнение в Python гарантирует корректную дедупликацию кириллицы в SQLite
    existing = next(
        (
            c for c in all_cats
            if c.name.strip().lower() == clean_name.lower()
            or (c.slug and c.slug.strip().lower() == base_slug.lower())
        ),
        None,
    )

    if existing:
        # Если передан icon_path, обновляем путь
        if icon_path:
            norm_icon = resolve_icon_url(icon_path, slug=existing.slug, allow_local_copy=allow_local_copy)
            if existing.icon_path != norm_icon:
                existing.icon_path = norm_icon
                db.commit()
                db.refresh(existing)
        return existing, False

    unique_slug = _generate_unique_slug(db, base_slug)
    norm_icon = resolve_icon_url(icon_path, slug=unique_slug, allow_local_copy=allow_local_copy) if icon_path else None

    new_cat = Category(
        name=clean_name,
        slug=unique_slug,
        icon_path=norm_icon,
    )
    db.add(new_cat)
    db.commit()
    db.refresh(new_cat)
    return new_cat, True


def _count_movies_by_category(db: Session, cats_lookup: Dict[int, Category]) -> Dict[int, int]:
    """Подсчитывает число валидных фильмов в каждой категории без создания Pydantic-схем."""
    rows = db.query(Movie.id, Movie.pnr, Movie.category_ids).all()
    counts: Dict[int, int] = {}
    for movie_id, pnr, raw_cids in rows:
        valid_ids = parse_category_ids(raw_cids, movie_info=f"id={movie_id} pnr='{pnr}'")
        for cid in valid_ids:
            if cid in cats_lookup:
                counts[cid] = counts.get(cid, 0) + 1
    return counts


def _group_movie_rows_by_category(db: Session, cats_lookup: Dict[int, Category]) -> Dict[int, List[Movie]]:
    """Группирует ORM-модели фильмов по ID категорий до создания Pydantic-схем."""
    movies = db.query(Movie).order_by(Movie.id.desc()).all()
    movies_by_cat: Dict[int, List[Movie]] = {}

    for m in movies:
        valid_ids = parse_category_ids(m.category_ids, movie_info=f"id={m.id} pnr='{m.pnr}'")
        if not valid_ids:
            continue
        for cid in valid_ids:
            if cid in cats_lookup:
                movies_by_cat.setdefault(cid, []).append(m)

    return movies_by_cat


# ==============================================================================
# 1. КАТЕГОРИИ
# ==============================================================================

@router.get(
    "/catalog/categories",
    response_model=List[CategoryCatalogItem],
    summary="Список категорий для каталога иконок",
)
def get_catalog_categories(
    include_empty: bool = Query(False, description="Включать ли категории без привязанных фильмов"),
    db: Session = Depends(get_db),
):
    """
    Возвращает список категорий каталога (id, title, icon_url, icon_path).

    ТРЕБОВАНИЯ:
    1. Исключаются категории 'Новое' и 'Популярное' (обрабатываются отдельно).
    2. Если include_empty=False (по умолчанию): пустые категории отфильтровываются.
    3. Если include_empty=True: возвращаются все доступные категории из БД.
    4. При отсутствии icon_path отдается fallback на дефолтную иконку.
    """
    all_categories, cats_lookup = _get_categories_ordered(db)
    counts_by_cat = _count_movies_by_category(db, cats_lookup)

    if include_empty:
        target_cats = [
            cat for cat in all_categories
            if not is_popular_category(cat.name)
            and not (cat.slug and is_popular_category(cat.slug))
            and cat.id != 0
        ]
    else:
        target_cats = [
            cat for cat in all_categories
            if not is_popular_category(cat.name)
            and not (cat.slug and is_popular_category(cat.slug))
            and counts_by_cat.get(cat.id, 0) > 0
        ]

    return [
        CategoryCatalogItem(
            id=cat.id,
            title=cat.title,
            name=cat.name,
            slug=cat.slug,
            icon_path=cat.icon_path,
            icon_url=cat.icon_url,
            movies_count=counts_by_cat.get(cat.id, 0),
        )
        for cat in target_cats
    ]


@router.get(
    "/categories",
    response_model=List[CategoryWithMovies],
    summary="Список непустых категорий с пагинацией и фильмами (Infinite Scroll)",
)
def get_categories_paginated(
    offset: int = Query(0, ge=0, le=100_000, description="Смещение пагинации категорий"),
    limit: int = Query(5, ge=1, le=50, description="Количество категорий в порции"),
    exclude_popular: bool = Query(True, description="Исключать категорию 'Новое и популярное'"),
    db: Session = Depends(get_db),
):
    """
    Возвращает порцию категорий (offset/limit) вместе со списком фильмов.

    ТРЕБОВАНИЯ:
    1. Исключаются категории 'Новое' и 'Популярное' (выводятся в отдельной фиксированной секции).
    2. Фильтрация пустых категорий: категории, к которым не привязан ни один фильм
       (или фильмы которых не прошли валидацию), НЕ отправляются на фронтенд.
    3. Пагинация (offset/limit) применяется строго к списку непустых категорий.
    """
    all_categories, cats_lookup = _get_categories_ordered(db)
    movies_by_cat = _group_movie_rows_by_category(db, cats_lookup)

    non_empty_categories = []
    for cat in all_categories:
        if exclude_popular and (is_popular_category(cat.name) or (cat.slug and is_popular_category(cat.slug))):
            continue
        cat_movies = movies_by_cat.get(cat.id)
        if not cat_movies:
            continue
        non_empty_categories.append((cat, cat_movies))

    paged = non_empty_categories[offset: offset + limit]
    movie_item_cache: Dict[int, MovieCatalogItem] = {}

    result = []
    for cat, cat_movies in paged:
        cat_items: List[MovieCatalogItem] = []
        for m in cat_movies:
            item = movie_item_cache.get(m.id)
            if item is None:
                item = MovieCatalogItem(**m.to_dict(cats_lookup))
                movie_item_cache[m.id] = item
            cat_items.append(item)
        result.append(
            CategoryWithMovies(
                id=cat.id,
                title=cat.title,
                name=cat.name,
                slug=cat.slug or "",
                icon_path=cat.icon_path,
                icon_url=cat.icon_url,
                movies=cat_items,
            )
        )
    return result


def _validate_http_icon_path(raw_icon: Optional[str]) -> Optional[str]:
    """Отклоняет попытки передать локальный путь к файлу на сервере через HTTP API."""
    if not raw_icon:
        return None
    s = str(raw_icon).strip()
    if not s:
        return None
    if ".." in s:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Недопустимый путь к иконке",
        )
    if s.startswith(("http://", "https://", "/media/", "/images/", "../IMAGES/")):
        return s
    # Проверяем, не указывает ли строка на реальный локальный файл на диске вне стандартных иконок
    p = Path(s).expanduser()
    if p.is_absolute():
        try:
            if p.resolve().is_file():
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Локальные пути к файлам сервера запрещены в HTTP API",
                )
        except HTTPException:
            raise
        except OSError:
            pass
    elif (Path.cwd() / p).is_file():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Локальные пути к файлам сервера запрещены в HTTP API",
        )
    return s


@router.post(
    "/categories",
    response_model=CategoryRead,
    status_code=status.HTTP_201_CREATED,
    summary="Создание новой категории",
    dependencies=[Depends(require_admin_elevated), Depends(verify_csrf_origin)],
)
def create_category(payload: CategoryCreate, db: Session = Depends(get_db)):
    """
    Создает новую категорию с проверкой на дубликаты по имени (case-insensitive)
    и автогенерацией уникального slug.
    """
    clean_name = (payload.name or payload.title or "").strip()
    if not clean_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Название категории обязательно",
        )

    if is_popular_category(clean_name):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Категория 'Новое и популярное' управляется отдельным системным флагом фильма (is_new_and_popular) и не создается как отдельная категория.",
        )

    safe_icon = _validate_http_icon_path(payload.icon_path or payload.icon_url)
    cat, created = get_or_create_category(
        db=db,
        name=clean_name,
        slug=payload.slug,
        icon_path=safe_icon,
        allow_local_copy=False,
    )

    return CategoryRead(
        id=cat.id,
        title=cat.title,
        name=cat.name,
        slug=cat.slug or "",
        icon_path=cat.icon_path,
        icon_url=cat.icon_url,
        movies_count=0,
    )


# ==============================================================================
# 2. ФИЛЬМЫ (КАТАЛОГ И ТРЕКИ)
# ==============================================================================

@router.get(
    "/movies",
    response_model=List[MovieCatalogItem],
    summary="Список фильмов для каталога и горизонтальных треков",
)
def get_movies(
    category_id: Optional[int] = Query(None, ge=1, le=1_000_000, description="Фильтр по ID категории"),
    category_slug: Optional[str] = Query(None, max_length=100, description="Фильтр по slug категории"),
    category_tag: Optional[str] = Query(None, max_length=50, description="Фильтр по статусу/категории ('new', 'popular', 'new_popular', 'none')"),
    is_popular: Optional[bool] = Query(None, description="Фильтр фильмов для 'Новое и популярное'"),
    is_new_popular: Optional[bool] = Query(None, description="Фильтр фильмов для 'Новое и популярное'"),
    limit: int = Query(50, ge=1, le=50, description="Количество фильмов"),
    offset: int = Query(0, ge=0, le=100_000, description="Смещение для пагинации"),
    db: Session = Depends(get_db),
):
    """
    Возвращает список фильмов для каталога и треков.
    Поддерживает фильтрацию по category_id, category_slug, category_tag и флагу is_new_and_popular.
    Фильтрация и пагинация выполняются до создания Pydantic-схем.
    """
    cats_lookup = _get_categories_lookup(db)
    query = db.query(Movie)

    popular_flag = is_popular if is_popular is not None else is_new_popular
    is_pop_slug = bool(category_slug and is_popular_category(category_slug))
    if popular_flag is None and is_pop_slug:
        popular_flag = True

    if category_tag is not None:
        tag_val = category_tag.strip().lower()
        if tag_val in ("popular", "популярные", "популярное"):
            query = query.filter(Movie.category_tag.in_(["popular", "new_popular"]))
        elif tag_val in ("new", "новые", "новинки"):
            query = query.filter(Movie.category_tag.in_(["new", "new_popular"]))
        else:
            query = query.filter(Movie.category_tag == tag_val)
    elif popular_flag is not None:
        if popular_flag:
            query = query.filter(Movie.category_tag.in_(["new_popular", "popular"]))
        else:
            query = query.filter(Movie.category_tag.notin_(["new_popular", "popular"]))

    # Поиск целевого ID категории, если передан category_slug (и это не системный статус 'popular')
    target_category_id = category_id
    if target_category_id is None and category_slug and not is_pop_slug:
        cat_match = next((c for c in cats_lookup.values() if c.slug == category_slug), None)
        if cat_match:
            target_category_id = cat_match.id
        else:
            return []

    # Когда фильтрация выражается напрямую в SQL, выполняем ORDER BY / OFFSET / LIMIT в БД до создания схем
    if target_category_id is None and (category_tag is not None or popular_flag is not None):
        if popular_flag is True and category_tag is None:
            # Для витрины «Новое и популярное» применяем единый гостевой профиль рекомендаций
            pool_movies = query.order_by(Movie.id.desc()).all()
            ranked_movies = _rank_movies_for_guest_profile(db, pool_movies, mode="new_popular")
            selected_movies = ranked_movies[offset: offset + limit]
            return [MovieCatalogItem(**m.to_dict(cats_lookup)) for m in selected_movies]
        selected_movies = (
            query.order_by(Movie.id.desc())
            .offset(offset)
            .limit(limit)
            .all()
        )
        return [MovieCatalogItem(**m.to_dict(cats_lookup)) for m in selected_movies]

    # Для фильтра по category_ids ограничиваем SQL-выборку непустыми category_ids и останавливаемся на offset + limit
    movies = (
        query.filter(Movie.category_ids.isnot(None), Movie.category_ids != "")
        .order_by(Movie.id.desc())
        .all()
    )
    selected_movies: List[Movie] = []
    matched_count = 0
    for m in movies:
        valid_ids = parse_category_ids(m.category_ids, movie_info=f"id={m.id} pnr='{m.pnr}'")

        if target_category_id is not None:
            if target_category_id not in valid_ids:
                continue
        elif not valid_ids:
            # Для общего каталога пропускаем фильмы без валидных категорий
            continue

        if matched_count >= offset:
            selected_movies.append(m)
            if len(selected_movies) >= limit:
                break
        matched_count += 1

    return [MovieCatalogItem(**m.to_dict(cats_lookup)) for m in selected_movies]


# ==============================================================================
# 3. БАННЕРЫ (ПРОМО-СЛАЙДЕР)
# ==============================================================================

@router.get(
    "/banners",
    response_model=List[MovieBannerItem],
    summary="Список фильмов для главного промо-слайдера",
)
def get_banners(
    limit: int = Query(10, ge=1, le=20, description="Количество слайдов"),
    db: Session = Depends(get_db),
):
    """
    Возвращает фильмы для промо-слайдера.
    ПРАВИЛО: Возвращаются ТОЛЬКО фильмы с флагом is_hero_banner = True.
    """
    cats_lookup = _get_categories_lookup(db)
    banners = (
        db.query(Movie)
        .filter(Movie.is_hero_banner == True)
        .order_by(Movie.id.desc())
        .all()
    )
    ranked_banners = _rank_movies_for_guest_profile(db, banners, mode="hero_banner")[:limit]
    return [MovieBannerItem(**b.to_dict(cats_lookup)) for b in ranked_banners]


# ==============================================================================
# 4. ПОИСК ФИЛЬМОВ И СЕРИАЛОВ (ДО /movies/{identifier}!)
# ==============================================================================

@router.get(
    "/movies/search",
    response_model=MovieSearchResponse,
    summary="Быстрый каскадный поиск фильмов и сериалов по названию",
)
def search_movies(
    q: str = Query(..., min_length=1, max_length=100, description="Поисковый запрос (название или PNR)"),
    limit: int = Query(10, ge=1, le=20, description="Максимальное число результатов"),
    is_series: Optional[bool] = Query(
        None,
        description="Опциональный фильтр: true — только сериалы, false — только фильмы",
    ),
    db: Session = Depends(get_db),
):
    """
    Ищет фильмы и сериалы через 4-ступенчатый каскад:
    1. Прямой поиск по русскому и оригинальному английскому названию (и точному PNR).
    2. Автоисправление ошибочной раскладки QWERTY <-> ЙЦУКЕН.
    3. Фонетическая транслитерация русского названия, набранного латиницей.
    4. Нечёткий поиск при опечатках (Damerau-Levenshtein).
    """
    result = search_movies_cascade(db, q, limit=limit, is_series=is_series)
    return MovieSearchResponse(
        query=result.query,
        corrected_query=result.corrected_query,
        match_type=result.match_type,
        total=len(result.items),
        items=[
            MovieSearchItem(
                id=row.id,
                pnr=row.pnr,
                title=row.title,
                original_title=row.original_title,
                is_series=row.is_series,
                year=row.year,
                poster_url=row.poster_url,
            )
            for row in result.items
        ],
    )


# ==============================================================================
# 5. ДЕТАЛКА, СОЗДАНИЕ И УДАЛЕНИЕ ФИЛЬМА
# ==============================================================================

@router.get(
    "/movies/{identifier}",
    response_model=MovieDetail,
    summary="Получение полной информации о фильме по ID или PNR",
)
def get_movie_by_id_or_pnr(
    identifier: str = PathParam(..., min_length=1, max_length=32),
    db: Session = Depends(get_db),
):
    """Возвращает детальную карточку фильма по его ID или уникальному PNR коду."""
    clean_id = identifier.strip()
    movie = None
    if clean_id.isdigit():
        movie = db.query(Movie).filter(Movie.id == int(clean_id)).first()
    if not movie:
        movie = db.query(Movie).filter(func.upper(Movie.pnr) == clean_id.upper()).first()
    if not movie:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Фильм с идентификатором '{clean_id}' не найден",
        )
    cats_lookup = _get_categories_lookup(db)
    return MovieDetail(**movie.to_dict(cats_lookup, include_episodes=True))


@router.post(
    "/movies",
    response_model=MovieDetail,
    status_code=status.HTTP_201_CREATED,
    summary="Добавление нового фильма в базу данных",
    dependencies=[Depends(require_admin_elevated), Depends(verify_csrf_origin)],
)
def create_movie(payload: MovieCreate, db: Session = Depends(get_db)):
    """
    Создает новую запись фильма в таблице movies.
    Поддерживает ввод категорий ID через запятую ("1,4,6") или массивом [1, 4].
    Если переданы названия категорий (например, 'Боевики, Драмы') — находит их ID
    или автоматически создает категорию в таблице categories.
    """
    pnr = payload.pnr
    if not pnr:
        pnr = _generate_unique_pnr(db)
    else:
        pnr = pnr.strip().upper()
        if not is_valid_pnr(pnr):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="PNR должен состоять из 6 цифр и латинских согласных (BCDFGHJKLMNPQRSTVWXYZ)",
            )
        existing = db.query(Movie.id).filter(Movie.pnr == pnr).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Фильм с PNR '{pnr}' уже существует в базе данных",
            )

    # Разрешаем переданные категории к списку числовых ID
    all_inputs = payload.get_all_category_inputs()
    resolved_ids: List[int] = []
    cats_lookup = _get_categories_lookup(db)

    is_pop = payload.is_new_and_popular or payload.is_new_popular or payload.is_popular

    for raw in all_inputs:
        if raw is None:
            continue
        if isinstance(raw, (list, tuple)):
            for item in raw:
                s_item = str(item).strip()
                if s_item.isdigit():
                    resolved_ids.append(int(s_item))
                elif s_item:
                    if is_popular_category(s_item):
                        is_pop = True
                        continue
                    cat, _ = get_or_create_category(db, s_item)
                    cats_lookup[cat.id] = cat
                    resolved_ids.append(cat.id)
        else:
            s_raw = str(raw).strip()
            for part in s_raw.replace(";", ",").split(","):
                part_clean = part.strip()
                if not part_clean:
                    continue
                if part_clean.isdigit():
                    resolved_ids.append(int(part_clean))
                else:
                    if is_popular_category(part_clean):
                        is_pop = True
                        continue
                    cat, _ = get_or_create_category(db, part_clean)
                    cats_lookup[cat.id] = cat
                    resolved_ids.append(cat.id)

    # Дедупликация и форматирование в строку "1,4,6"
    clean_cat_ids_str = format_category_ids(resolved_ids)

    movie_page_url = payload.movie_page_url or f"/movie/video/{pnr}.mp4"
    desktop_banner = payload.banner or payload.banner_desktop_url or ""
    mobile_banner = payload.mobile_poster or payload.banner_mobile_url or ""
    trailer_val = payload.trailer or payload.trailer_url

    cat_tag = payload.category_tag or ("new_popular" if is_pop else "none")

    movie = Movie(
        pnr=pnr,
        title=payload.title.strip(),
        original_title=payload.original_title.strip() if payload.original_title and payload.original_title.strip() else None,
        description=payload.description.strip(),
        plot=payload.plot.strip() if payload.plot else None,
        duration=str(payload.duration).strip(),
        quality=payload.quality.strip(),
        poster_url=payload.poster_url.strip(),
        banner=desktop_banner.strip(),
        mobile_poster=mobile_banner.strip(),
        banner_desktop_url=desktop_banner.strip(),
        banner_mobile_url=mobile_banner.strip(),
        movie_page_url=movie_page_url.strip(),
        category_ids=clean_cat_ids_str,
        category_tag=cat_tag,
        is_hero_banner=bool(payload.is_hero_banner),
        is_series=bool(payload.is_series),
        rating=payload.rating,
        year=payload.year,
        imdb_id=payload.imdb_id,
        rating_manual=bool(payload.rating_manual),
        logo_url=payload.logo_url.strip() if payload.logo_url else None,
        trailer=trailer_val.strip() if trailer_val else None,
        trailer_url=trailer_val.strip() if trailer_val else None,
    )

    try:
        db.add(movie)
        db.commit()
        db.refresh(movie)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Ошибка целостности данных при сохранении фильма: {exc}",
        )

    return MovieDetail(**movie.to_dict(cats_lookup, include_episodes=True))


@router.delete(
    "/movies/{pnr}",
    status_code=status.HTTP_200_OK,
    summary="Удаление фильма по PNR",
    dependencies=[Depends(require_admin_elevated), Depends(verify_csrf_origin)],
)
def delete_movie(
    pnr: str = PathParam(..., min_length=1, max_length=16),
    db: Session = Depends(get_db),
):
    """Удаляет фильм из базы данных по его PNR."""
    clean_pnr = pnr.strip().upper()
    movie = db.query(Movie).filter(Movie.pnr == clean_pnr).first()
    if not movie:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Фильм с PNR '{clean_pnr}' не найден",
        )
    db.delete(movie)
    db.commit()
    return {"status": "success", "message": f"Фильм с PNR {clean_pnr} успешно удален"}


@router.post(
    "/movies/{pnr}/episodes",
    response_model=EpisodeRead,
    status_code=status.HTTP_201_CREATED,
    summary="Добавление серии к сериалу по PNR",
    dependencies=[Depends(require_admin_elevated), Depends(verify_csrf_origin)],
)
def create_episode(
    payload: EpisodeCreate,
    pnr: str = PathParam(..., min_length=1, max_length=16),
    db: Session = Depends(get_db),
):
    """Добавляет серию к существующему сериалу. Запрещает добавление к обычному фильму."""
    clean_pnr = pnr.strip().upper()
    movie = db.query(Movie).filter(Movie.pnr == clean_pnr).first()
    if not movie:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Сериал с PNR '{clean_pnr}' не найден",
        )
    if not movie.is_series:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Запись '{movie.title}' [{clean_pnr}] является фильмом, а не сериалом. Добавление серий запрещено.",
        )

    video_url = payload.video_url or f"/movie/video/{clean_pnr}_s{payload.season:02d}e{payload.episode:02d}.mp4"
    ep = Episode(
        movie_id=movie.id,
        season=payload.season,
        episode=payload.episode,
        title=payload.title.strip() if payload.title else None,
        duration=str(payload.duration).strip(),
        quality=payload.quality.strip(),
        video_url=video_url.strip(),
    )
    try:
        db.add(ep)
        db.commit()
        db.refresh(ep)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Серия S{payload.season:02d}E{payload.episode:02d} уже существует у сериала '{clean_pnr}'",
        )
    return EpisodeRead(**ep.to_dict())


@router.delete(
    "/movies/{pnr}/episodes/{season}/{episode}",
    status_code=status.HTTP_200_OK,
    summary="Удаление конкретной серии сериала",
    dependencies=[Depends(require_admin_elevated), Depends(verify_csrf_origin)],
)
def delete_episode(
    pnr: str = PathParam(..., min_length=1, max_length=16),
    season: int = PathParam(..., ge=1, le=100),
    episode: int = PathParam(..., ge=1, le=1000),
    db: Session = Depends(get_db),
):
    """Удаляет указанную серию сериала по PNR, номеру сезона и серии."""
    clean_pnr = pnr.strip().upper()
    movie = db.query(Movie).filter(Movie.pnr == clean_pnr).first()
    if not movie:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Сериал с PNR '{clean_pnr}' не найден",
        )
    ep = (
        db.query(Episode)
        .filter(Episode.movie_id == movie.id, Episode.season == season, Episode.episode == episode)
        .first()
    )
    if not ep:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Серия S{season:02d}E{episode:02d} не найдена у сериала '{clean_pnr}'",
        )
    db.delete(ep)
    db.commit()
    return {"status": "success", "message": f"Серия S{season:02d}E{episode:02d} удалена"}
